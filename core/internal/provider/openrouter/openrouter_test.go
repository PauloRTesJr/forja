package openrouter

import (
	"bytes"
	"context"
	"encoding/json"
	"image"
	"image/png"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"forja/internal/engineapi"
	"forja/internal/store"
)

const key = "openrouter-test-key"

// models is what GET /models answers: the one model of OpenRouter's documentation, then ones
// Forja cannot call.
const models = `{"data":[
 {"id":"acme/text-only","name":"Text only","created":3,"input_modalities":[{"type":"text"}],
  "output_modalities":[{"type":"3d","format":"glb"}],"pricing":{"request":"1"},"supported_parameters":{}},
 {"id":"acme/stl","name":"STL only","created":4,"input_modalities":[{"type":"image"}],
  "output_modalities":[{"type":"3d","format":"stl"}],"pricing":{"request":"1"},
  "supported_parameters":{"output_format":{"type":"enum","values":["stl"]}}},
 {"id":"acme/old","canonical_slug":"acme/old-1","name":"Old","created":1,"input_modalities":[{"type":"image"}],
  "output_modalities":[{"type":"3d","format":"glb"}],"pricing":{"request":"0.5"},"supported_parameters":{"seed":{"type":"integer"}}},
 {"id":"tencent/hy-3d-3.6","canonical_slug":"tencent/hy-3d-3.6-20261127","name":"Tencent: HY 3D 3.6","created":2,
  "description":"Textured meshes.",
  "input_modalities":[{"type":"text"},{"type":"image","supported_inputs":{
    "formats":{"type":"enum","values":["image/jpeg","image/png"]},
    "max_content_size_bytes":{"value":4194304,"unit":"byte"},"max_total_content_size_bytes":{"value":18874368,"unit":"byte"},
    "side_length":{"type":"integer","min":128,"max":5000,"unit":"pixel"}}}],
  "output_modalities":[{"type":"3d","format":"obj"},{"type":"3d","format":"glb"}],
  "pricing":{"request":"1.4","image_request":"1.3"},
  "supported_parameters":{"output_format":{"type":"enum","values":["glb"],"default":"glb"},
    "face_count":{"type":"range","min":3000,"max":1500000},"enable_pbr":{"type":"boolean"},"images":{"type":"boolean"}}}]}`

// fake is OpenRouter's 3D API. polls are the answers to polling, the last one repeated.
type fake struct {
	*httptest.Server
	mu       sync.Mutex
	polls    []string
	polled   int
	onPoll   func() // runs at each poll
	refuse   []int  // statuses the next submissions get
	submits  int
	body     map[string]any
	pollURL  string // replaces the address a submission answers with
	linkFail int    // how many signed links fail before one works
	links    int
	mesh     string
	leaks    []string
}

const (
	queued     = `{"status":"queued","status_detail":"queued_at_provider"}`
	generating = `{"status":"in_progress","status_detail":"generating"}`
	finalizing = `{"status":"in_progress","status_detail":"finalizing"}`
	failed     = `{"status":"failed","error":"The provider rejected the image."}`
)

func (f *fake) completed(usage string) string {
	return `{"status":"completed"` + usage + `,"unsigned_urls":["` + f.URL + `/3d/job-1/content"]}`
}

func newFake(t *testing.T) *fake {
	t.Helper()
	b, e, w := retryBase, pollEvery, maxWait
	retryBase, pollEvery, maxWait = time.Millisecond, time.Millisecond, 5*time.Second
	t.Cleanup(func() { retryBase, pollEvery, maxWait = b, e, w })
	f := &fake{mesh: "glTF\x02\x00\x00\x00 fake mesh"}
	f.Server = httptest.NewServer(http.HandlerFunc(f.serve))
	t.Cleanup(f.Close)
	f.polls = []string{queued, generating, finalizing, f.completed(`,"usage":{"cost":1.95,"is_byok":false}`)}
	return f
}

func (f *fake) serve(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	auth := r.Header.Get("Authorization")
	if strings.HasPrefix(r.URL.Path, "/signed/") {
		if auth != "" {
			f.leaks = append(f.leaks, r.URL.Path)
		}
		if f.links <= f.linkFail {
			w.WriteHeader(503)
			return
		}
		_, _ = w.Write([]byte(f.mesh))
		return
	}
	if auth != "Bearer "+key {
		w.WriteHeader(401)
		_, _ = w.Write([]byte(`{"title":"Credentials required","detail":"Send a key.","error":{"code":401,"message":"Authentication required."}}`))
		return
	}
	switch r.Method + " " + r.URL.Path {
	case "GET /3d/models":
		_, _ = w.Write([]byte(models))
	case "POST /3d":
		f.submits++
		if len(f.refuse) > 0 {
			status := f.refuse[0]
			f.refuse = f.refuse[1:]
			w.WriteHeader(status)
			_, _ = w.Write([]byte(`{"detail":"Add credits to continue."}`))
			return
		}
		f.body = nil
		_ = json.NewDecoder(r.Body).Decode(&f.body)
		at := f.pollURL
		if at == "" {
			at = f.URL + "/3d/job-1"
		}
		w.WriteHeader(202)
		_ = json.NewEncoder(w).Encode(map[string]any{"id": "job-1", "generation_id": "job-1", "polling_url": at})
	case "GET /3d/job-1":
		answer := f.polls[min(f.polled, len(f.polls)-1)]
		f.polled++
		if f.onPoll != nil {
			f.onPoll()
		}
		if answer == "" {
			w.WriteHeader(502)
			return
		}
		_, _ = w.Write([]byte(answer))
	case "GET /3d/job-1/content":
		f.links++
		http.Redirect(w, r, f.URL+"/signed/"+strings.Repeat("x", f.links), http.StatusFound)
	default:
		w.WriteHeader(404)
	}
}

func newProvider(t *testing.T, f *fake, k string) (*Provider, *store.Store) {
	t.Helper()
	st, err := store.Open(filepath.Join(t.TempDir(), "store"))
	if err != nil {
		t.Fatal(err)
	}
	p := New("openrouter", k, []string{"tencent/hy-3d-3.6"}, st)
	p.API = f.URL + "/3d"
	return p, st
}

func picture(t *testing.T, st *store.Store, side int) string {
	t.Helper()
	var b bytes.Buffer
	if err := png.Encode(&b, image.NewGray(image.Rect(0, 0, side, side))); err != nil {
		t.Fatal(err)
	}
	ref, err := st.Put(&b)
	if err != nil {
		t.Fatal(err)
	}
	return ref
}

// run runs one shape stage and returns what it cost: nil when nothing was billed, and -1 when
// it was billed without an amount.
func run(t *testing.T, ctx context.Context, p *Provider, s engineapi.StageSpec) (*engineapi.Run, *float64, string) {
	t.Helper()
	evs := make(chan engineapi.Event, 64)
	s.ID = "shape"
	if s.Model == "" {
		s.Model = "tencent/hy-3d-3.6"
	}
	out, err := p.Run(ctx, engineapi.RunRequest{Seed: 7, Stages: []engineapi.StageSpec{s}}, evs)
	if err != nil {
		t.Fatal(err)
	}
	close(evs)
	var bill *float64
	var notes []string
	for ev := range evs {
		switch ev.Type {
		case "stage.billed":
			v, ok := ev.Data["usd"].(float64)
			if !ok {
				v = -1
			}
			bill = &v
		case "stage.log":
			notes = append(notes, ev.Data["message"].(string))
		}
	}
	return out, bill, strings.Join(notes, " | ")
}

func errorOf(r *engineapi.Run) string {
	if r.Error == nil {
		return ""
	}
	return *r.Error
}

func TestARunSendsEachViewAndStoresTheMesh(t *testing.T) {
	f := newFake(t)
	p, st := newProvider(t, f, key)
	img := picture(t, st, 256)
	got, bill, notes := run(t, context.Background(), p, engineapi.StageSpec{Inputs: []string{img, img, img}, Views: []string{"", "left", "back"}})
	if got.Status != "succeeded" {
		t.Fatalf("%s: %s", got.Status, errorOf(got))
	}
	if outs := got.Stages["shape"].Outputs; len(outs) != 1 || outs[0].Kind != "mesh/glb" || !st.Has(outs[0].Hash) {
		t.Fatalf("outputs %+v", outs)
	}
	uri, _ := f.body["image_url"].(string)
	sides, _ := f.body["images"].([]any)
	if !strings.HasPrefix(uri, "data:image/png;base64,") || f.body["model"] != "tencent/hy-3d-3.6" ||
		f.body["output_format"] != "glb" || f.body["enable_pbr"] != true || len(sides) != 2 {
		t.Fatalf("body %v", f.body)
	}
	var sent []string
	for _, s := range sides {
		m := s.(map[string]any)
		if !strings.HasPrefix(m["url"].(string), "data:image/png;base64,") {
			t.Fatalf("side view %v", m)
		}
		sent = append(sent, m["role"].(string))
	}
	if !slices.Equal(sent, []string{"left_view", "back_view"}) {
		t.Fatalf("roles %v", sent)
	}
	// Only parameters the model lists: another is a 400.
	for _, k := range []string{"seed", "prompt", "face_count"} {
		if _, ok := f.body[k]; ok {
			t.Errorf("sent %s", k)
		}
	}
	if bill == nil || *bill != 1.95 {
		t.Fatalf("billed %v", bill)
	}
	if notes != "Waiting in OpenRouter's queue | Running on OpenRouter | OpenRouter is storing the mesh" {
		t.Fatalf("notes %s", notes)
	}
	if len(f.leaks) > 0 {
		t.Fatalf("the key went to the signed link: %v", f.leaks)
	}
}

func TestModelsAreDescribedAsForjaUsesThem(t *testing.T) {
	f := newFake(t)
	p, _ := newProvider(t, f, key)
	ctx := context.Background()
	got, err := p.Models(ctx)
	if err != nil || len(got) != 1 {
		t.Fatalf("%v %v", got, err)
	}
	m := got[0]
	if !m.Ready() || !m.Does("shape") || !m.Does("texture") || !slices.Equal(m.Views, engineapi.Views) ||
		m.Price == nil || m.Price.Amount != 1.3 || m.Price.Unit != engineapi.PerCall || m.Weights.Revision != "tencent/hy-3d-3.6-20261127" {
		t.Fatalf("model %+v", m)
	}
	// A new connection starts with every model Forja can use, the newest first.
	if ids, err := p.Starters(ctx); err != nil || !slices.Equal(ids, []string{"tencent/hy-3d-3.6", "acme/old"}) {
		t.Fatalf("starters %v %v", ids, err)
	}
	if p.entry("tencent/hy-3d-3.6").Rank <= p.entry("acme/old").Rank {
		t.Fatal("an older model ranks above a newer one")
	}
	page, err := p.Search(ctx, "", "")
	if err != nil || len(page.Models) != 4 {
		t.Fatalf("%+v %v", page, err)
	}
	for _, c := range page.Models {
		if usable := c.ID == "tencent/hy-3d-3.6" || c.ID == "acme/old"; usable != (c.Problem == "") {
			t.Errorf("%s: problem %q", c.ID, c.Problem)
		}
		if c.Added != (c.ID == "tencent/hy-3d-3.6") {
			t.Errorf("%s: added %v", c.ID, c.Added)
		}
	}
	if page, _ := p.Search(ctx, "HY tencent", ""); len(page.Models) != 1 {
		t.Fatalf("search %+v", page.Models)
	}
	if c, err := p.Check(ctx, "acme/stl"); err != nil || c.Problem == "" {
		t.Fatalf("%+v %v", c, err)
	}
	if _, err := p.Check(ctx, "acme/none"); err == nil {
		t.Fatal("found a model OpenRouter does not list")
	}
}

func TestAModelWithoutSideViewsGetsTheFrontAloneAndItsSeed(t *testing.T) {
	f := newFake(t)
	p, st := newProvider(t, f, key)
	img := picture(t, st, 256)
	got, _, _ := run(t, context.Background(), p, engineapi.StageSpec{Model: "acme/old", Inputs: []string{img, img}, Views: []string{"", "back"}})
	if got.Status != "succeeded" || f.body["images"] != nil || f.body["enable_pbr"] != nil || f.body["output_format"] != nil || f.body["seed"] != 7.0 {
		t.Fatalf("%s %v", errorOf(got), f.body)
	}
}

func TestABadKeySaysSo(t *testing.T) {
	f := newFake(t)
	p, _ := newProvider(t, f, "wrong")
	err := p.Health(context.Background())
	if err == nil || !strings.Contains(err.Error(), "refused the API key") {
		t.Fatalf("%v", err)
	}
	if s, ok := err.(interface{ StatusCode() int }); !ok || s.StatusCode() != 401 {
		t.Fatalf("no status in %T", err)
	}
}

func TestOnlyAGenerationOpenRouterChargesForIsBilled(t *testing.T) {
	for name, c := range map[string]struct {
		set    func(*fake)
		status string
		says   string
		bill   float64 // 0: not billed; -1: billed, at the stage's price
	}{
		"failed":           {func(f *fake) { f.polls = []string{generating, failed} }, "failed", "rejected the image", 0},
		"no credits":       {func(f *fake) { f.refuse = []int{402} }, "failed", "Add credits", 0},
		"no amount given":  {func(f *fake) { f.polls = []string{f.completed("")} }, "succeeded", "", -1},
		"no download":      {func(f *fake) { f.polls = []string{`{"status":"completed","usage":{"cost":1.3}}`} }, "failed", "does not let this key download", 1.3},
		"not a GLB":        {func(f *fake) { f.mesh = "<html>" }, "failed", "not a GLB", 1.95},
		"expired":          {func(f *fake) { f.polls = []string{`{"status":"expired"}`} }, "failed", "no longer keeps", -1},
		"another host":     {func(f *fake) { f.pollURL = "https://elsewhere.example/3d/job-1" }, "failed", "unexpected address", -1},
		"never finishes":   {func(f *fake) { f.polls = []string{generating}; maxWait = 50 * time.Millisecond }, "failed", "in time", -1},
		"polls that fail":  {func(f *fake) { f.polls = []string{"", "", generating, "", f.completed(`,"usage":{"cost":2.6}`)} }, "succeeded", "", 2.6},
		"a link that dies": {func(f *fake) { f.linkFail = 2 }, "succeeded", "", 1.95},
	} {
		t.Run(name, func(t *testing.T) {
			f := newFake(t)
			c.set(f)
			p, st := newProvider(t, f, key)
			got, bill, _ := run(t, context.Background(), p, engineapi.StageSpec{Inputs: []string{picture(t, st, 256)}})
			if got.Status != c.status || !strings.Contains(errorOf(got), c.says) {
				t.Fatalf("%s: %s", got.Status, errorOf(got))
			}
			if (bill == nil) != (c.bill == 0) || (bill != nil && *bill != c.bill) {
				t.Fatalf("billed %v, want %v", bill, c.bill)
			}
			if f.submits != 1 {
				t.Fatalf("%d submissions", f.submits)
			}
		})
	}
}

// A submission is sent again only when OpenRouter certainly did not take it: any other failure
// may have left a generation that is billed.
func TestASubmissionIsSentAgainOnlyAfterARateLimit(t *testing.T) {
	for status, want := range map[int]int{429: 2, 500: 1, 503: 1} {
		f := newFake(t)
		f.refuse = []int{status}
		p, st := newProvider(t, f, key)
		run(t, context.Background(), p, engineapi.StageSpec{Inputs: []string{picture(t, st, 256)}})
		if f.submits != want {
			t.Errorf("after a %d: %d submissions, want %d", status, f.submits, want)
		}
	}
}

// OpenRouter cannot stop a generation it accepted, so a cancelled job is still charged.
func TestACancelledRunIsBilled(t *testing.T) {
	f := newFake(t)
	f.polls = []string{generating}
	p, st := newProvider(t, f, key)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	f.onPoll = cancel // by then OpenRouter has accepted it, however slow the machine
	got, bill, _ := run(t, ctx, p, engineapi.StageSpec{Inputs: []string{picture(t, st, 256)}})
	if got.Status != "cancelled" || bill == nil || *bill != -1 {
		t.Fatalf("%s, billed %v", got.Status, bill)
	}
}

func TestAnImageOutsideTheLimitsIsNotSent(t *testing.T) {
	f := newFake(t)
	p, st := newProvider(t, f, key)
	webp, _ := st.Put(strings.NewReader("RIFF\x00\x00\x00\x00WEBPVP8 "))
	big, _ := st.Put(strings.NewReader("\x89PNG" + strings.Repeat("x", 4<<20)))
	for ref, says := range map[string]string{picture(t, st, 64): "64x64", webp: "image/webp", big: "4.0 MB"} {
		got, bill, _ := run(t, context.Background(), p, engineapi.StageSpec{Inputs: []string{ref}})
		if got.Status != "failed" || !strings.Contains(errorOf(got), says) || bill != nil {
			t.Errorf("%s: %s", got.Status, errorOf(got))
		}
	}
	if f.submits != 0 {
		t.Fatalf("%d submissions", f.submits)
	}
}
