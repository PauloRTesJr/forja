package openrouter

import (
	"fmt"
	"slices"

	"forja/internal/engineapi"
	"forja/internal/provider/hosted"
)

// listed is a model as GET /models describes it: the fields Forja reads.
type listed struct {
	ID          string     `json:"id"`
	Slug        string     `json:"canonical_slug"`
	Name        string     `json:"name"`
	Created     int64      `json:"created"`
	Description string     `json:"description"`
	Inputs      []modality `json:"input_modalities"`
	Outputs     []struct {
		Format string `json:"format"`
	} `json:"output_modalities"`
	Pricing struct {
		Request      string `json:"request"`
		ImageRequest string `json:"image_request"`
	} `json:"pricing"`
	Params map[string]param `json:"supported_parameters"`
}

type modality struct {
	Type   string `json:"type"`
	Limits limits `json:"supported_inputs"`
}

// limits are what a model accepts of its images; a zero one is not limited.
type limits struct {
	Formats struct {
		Values []string `json:"values"`
	} `json:"formats"`
	Bytes struct {
		Value int `json:"value"`
	} `json:"max_content_size_bytes"`
	TotalBytes struct {
		Value int `json:"value"`
	} `json:"max_total_content_size_bytes"`
	Side struct {
		Min int `json:"min"`
		Max int `json:"max"`
	} `json:"side_length"`
}

// param is a request parameter a model takes. Values has other types than strings too.
type param struct {
	Type   string `json:"type"`
	Values []any  `json:"values"`
}

// roles name Forja's side views in a request.
var roles = map[string]string{"left": "left_view", "back": "back_view", "right": "right_view"}

// entry is a listed model as Forja uses it.
type entry struct {
	listed
	Rank   int
	Images limits
	Price  *engineapi.Price
	// Problem says why Forja cannot call the model; empty when it can.
	Problem string
}

func newEntry(m listed) *entry {
	e := &entry{listed: m}
	if e.Name == "" {
		e.Name = e.ID
	}
	price := m.Pricing.ImageRequest
	if price == "" {
		price = m.Pricing.Request
	}
	if v, ok := usd(price); ok {
		e.Price = &engineapi.Price{Amount: v, Unit: engineapi.PerCall, Currency: "USD"}
	}
	at := slices.IndexFunc(m.Inputs, func(in modality) bool { return in.Type == "image" })
	if at < 0 {
		e.Problem = "it does not take an image"
		return e
	}
	e.Images = m.Inputs[at].Limits
	if format, ok := m.Params["output_format"]; ok {
		if !slices.Contains(format.Values, any("glb")) {
			e.Problem = "it returns no GLB mesh"
		}
		return e
	}
	// Without the parameter the model picks the format: it must have GLB alone.
	for _, o := range m.Outputs {
		if o.Format != "glb" {
			e.Problem = "it cannot be asked for a GLB mesh"
		}
	}
	return e
}

func (e *entry) takes(name string) bool {
	_, ok := e.Params[name]
	return ok
}

// request is the body of a submission: the front view, the side views the model takes, and the
// switches for a GLB with roughness and metallic maps (decision 49). It refuses images outside
// the model's limits, which OpenRouter would refuse after the upload.
func (e *entry) request(images map[string]hosted.Input, seed int) (map[string]any, error) {
	body := map[string]any{"model": e.ID, "image_url": images["front"].DataURI()}
	total := 0
	var sides []map[string]string
	for _, v := range engineapi.Views {
		in, ok := images[v]
		if !ok || (v != "front" && !e.takes("images")) {
			continue
		}
		if err := e.fits(v, in); err != nil {
			return nil, err
		}
		total += len(in.Raw)
		if v != "front" {
			sides = append(sides, map[string]string{"role": roles[v], "url": in.DataURI()})
		}
	}
	if most := e.Images.TotalBytes.Value; most > 0 && total > most {
		return nil, fmt.Errorf("the images are %s together, over the %s %s takes", mb(total), mb(most), e.Name)
	}
	if len(sides) > 0 {
		body["images"] = sides
	}
	if e.takes("output_format") {
		body["output_format"] = "glb"
	}
	if e.takes("enable_pbr") {
		body["enable_pbr"] = true
	}
	if e.takes("seed") {
		body["seed"] = max(seed, 0)
	}
	return body, nil
}

func (e *entry) fits(view string, in hosted.Input) error {
	l := e.Images
	if len(l.Formats.Values) > 0 && !slices.Contains(l.Formats.Values, in.MIME) {
		return fmt.Errorf("%s does not take the %s view as %s", e.Name, view, in.MIME)
	}
	if most := l.Bytes.Value; most > 0 && len(in.Raw) > most {
		return fmt.Errorf("the %s view is %s, over the %s %s takes", view, mb(len(in.Raw)), mb(most), e.Name)
	}
	w, h := size(in.Raw)
	if w == 0 {
		return nil
	}
	if (l.Side.Min > 0 && min(w, h) < l.Side.Min) || (l.Side.Max > 0 && max(w, h) > l.Side.Max) {
		return fmt.Errorf("the %s view is %dx%d px; %s takes sides of %d to %d px", view, w, h, e.Name, l.Side.Min, l.Side.Max)
	}
	return nil
}

func mb(n int) string { return fmt.Sprintf("%.1f MB", float64(n)/(1<<20)) }

var runsOn = "OpenRouter"

func (e *entry) model() engineapi.Model {
	m := engineapi.Model{
		ID: e.ID, Name: e.Name, Family: "OpenRouter", Tasks: []string{"shape", "texture"}, Description: e.Description,
		// The list says nothing of a model's license: its page links the terms.
		License: engineapi.License{SPDX: "OpenRouter terms", Restrictions: []string{}, URL: "https://openrouter.ai/" + e.ID},
		Params:  map[string]any{}, Requires: map[string]any{},
		Status: "ready", Device: &runsOn, RunsOn: &runsOn, Fit: "hosted", Rank: e.Rank, Price: e.Price, AdapterVersion: "1",
		// The slug names the dated model version, as a weight revision does.
		Weights: engineapi.Weights{Repo: "OpenRouter", Revision: orDefault(e.Slug, e.ID)},
	}
	if e.takes("images") {
		m.Views = slices.Clone(engineapi.Views)
	}
	if e.Problem != "" {
		m.Status, m.Device, m.Tasks = "unsupported", nil, []string{}
		m.Description = "Forja cannot use it: " + e.Problem
	}
	return m
}

func (e *entry) catalog(added bool) engineapi.CatalogModel {
	m := e.model()
	return engineapi.CatalogModel{ID: e.ID, Name: e.Name, Description: e.Description, License: m.License, Price: e.Price,
		Tasks: m.Tasks, Problem: e.Problem, Added: added}
}
