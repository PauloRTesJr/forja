// Package fal is a model hub provider: models hosted on fal.ai, called through its queue API
// with one API key and billed per generation (docs/decisions.md, decision 16).
//
// Models are endpoints the user added (the recommended ones come first). Each is described by
// its OpenAPI schema (see schema.go), so a new endpoint needs no code. Inputs travel inline as
// data URIs and the result is downloaded into the core's store, so runs share the store.
package fal

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"path"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"forja/internal/config"
	"forja/internal/engineapi"
	"forja/internal/provider"
	"forja/internal/provider/hosted"
	"forja/internal/store"
)

// Vendor is the config value that selects this provider: kind = "api", vendor = "fal".
const Vendor = "fal"

// APIBase and QueueBase are fal's endpoints; tests point them at a fake server.
var (
	APIBase   = "https://api.fal.ai"
	QueueBase = "https://queue.fal.run"
)

// RecommendedIDs lists the recommended endpoints, for a newly connected hub.
func RecommendedIDs() []string {
	recommended := config.Catalog().Fal
	out := make([]string, len(recommended))
	for i, r := range recommended {
		out[i] = r.ID
	}
	return out
}

func rankOf(id string) (int, bool) {
	for _, r := range config.Catalog().Fal {
		if r.ID == id {
			return r.Rank, true
		}
	}
	return 0, false
}

const (
	// fal returns at most this many models per page when schemas are included.
	pageSize = 10
	stale    = 10 * time.Minute
	// callTimeout bounds one request to fal's API or queue; a submission carries its images inline.
	callTimeout = 2 * time.Minute
	// failures is how many transient errors in a row one request survives.
	failures = 5
)

// Waits that tests shorten: the first pause before a retry (it doubles), the longest pause
// between polls, how long the status stream may stay silent before polling takes over, and
// how long one generation may take, queue included, before it is cancelled.
var (
	retryBase  = time.Second
	pollMax    = 8 * time.Second
	streamIdle = 45 * time.Second
	maxWait    = 30 * time.Minute
)

type Provider struct {
	id      string
	key     string
	enabled []string
	st      *store.Store
	// API and Queue are fal's base URLs; tests point them at a fake.
	API, Queue string
	http       *http.Client

	mu      sync.Mutex
	entries map[string]*entry
	loaded  time.Time
	cancels map[string]string // run id -> the cancel URL of its current request
}

// entry is what Forja knows about one endpoint.
type entry struct {
	Spec
	Name, Description, Thumbnail, License string
	Price                                 *engineapi.Price
}

func New(id, key string, models []string, st *store.Store) *Provider {
	return &Provider{
		id: id, key: key, enabled: models, st: st, API: APIBase, Queue: QueueBase,
		http:    &http.Client{Transport: &http.Transport{MaxIdleConnsPerHost: 4, IdleConnTimeout: 90 * time.Second}},
		entries: map[string]*entry{}, cancels: map[string]string{},
	}
}

func (p *Provider) ID() string          { return p.id }
func (p *Provider) Kind() provider.Kind { return provider.KindAPI }
func (p *Provider) Paid() bool          { return true }

// SharesStore is true: runs read inputs from and write results to the core's store directly.
func (p *Provider) SharesStore() bool { return true }
func (p *Provider) HasArtifact(_ context.Context, ref string) (bool, error) {
	return p.st.Has(ref), nil
}
func (p *Provider) Upload(context.Context, string) error   { return nil }
func (p *Provider) Download(context.Context, string) error { return nil }

// call sends one request to fal's API or queue with the key. The key never goes anywhere else.
func (p *Provider) call(ctx context.Context, method, rawURL string, body any, out any) error {
	return p.request(ctx, method, rawURL, body, out, true)
}

// public reads fal's catalog, which needs no key. Sent with one, fal answered without the
// API descriptions Forja maps models from.
func (p *Provider) public(ctx context.Context, rawURL string, out any) error {
	return p.request(ctx, http.MethodGet, rawURL, nil, out, false)
}

func (p *Provider) request(ctx context.Context, method, rawURL string, body any, out any, withKey bool) error {
	var r io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			return err
		}
		r = bytes.NewReader(raw)
	}
	ctx, cancel := context.WithTimeout(ctx, callTimeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, method, rawURL, r)
	if err != nil {
		return err
	}
	if withKey {
		req.Header.Set("Authorization", "Key "+p.key)
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := p.http.Do(req)
	if err != nil {
		return fmt.Errorf("cannot reach fal.ai: %w", err)
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 32<<20))
	if resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden {
		return &hosted.HTTPError{Status: resp.StatusCode, Msg: "fal.ai refused the API key"}
	}
	if resp.StatusCode >= 400 {
		return &hosted.HTTPError{Status: resp.StatusCode, Msg: fmt.Sprintf("fal.ai answered %s: %s", resp.Status, problemOf(raw))}
	}
	if err != nil {
		return fmt.Errorf("reading fal.ai's answer: %w", err)
	}
	if out != nil {
		return json.Unmarshal(raw, out)
	}
	return nil
}

// unsent reports a submission fal.ai certainly did not take: refused for load, or never sent.
// Any other failure may have queued a generation that is billed, so it is not tried again.
func unsent(err error) bool {
	var he *hosted.HTTPError
	if errors.As(err, &he) {
		return he.Status == http.StatusTooManyRequests || he.Status == http.StatusServiceUnavailable
	}
	return hosted.NeverSent(err)
}

func again(ctx context.Context, retryable func(error) bool, fn func() error) error {
	return hosted.Retry{Base: retryBase, Max: pollMax, Tries: failures}.Do(ctx, retryable, fn)
}

// problemOf pulls a readable message out of fal's error bodies.
func problemOf(raw []byte) string {
	var doc struct {
		Detail any `json:"detail"`
		Error  struct {
			Message string `json:"message"`
		} `json:"error"`
	}
	if json.Unmarshal(raw, &doc) == nil {
		if doc.Error.Message != "" {
			return doc.Error.Message
		}
		switch d := doc.Detail.(type) {
		case string:
			return d
		case []any:
			var msgs []string
			for _, item := range d {
				if m, ok := item.(map[string]any); ok {
					msgs = append(msgs, fmt.Sprint(m["loc"], ": ", m["msg"]))
				}
			}
			return strings.Join(msgs, "; ")
		}
	}
	return strings.TrimSpace(string(raw))
}

// Health checks the key with a call that costs nothing: a price lookup.
func (p *Provider) Health(ctx context.Context) error {
	probe := "fal-ai/trellis-2"
	if len(p.enabled) > 0 {
		probe = p.enabled[0]
	}
	return p.call(ctx, http.MethodGet, p.API+"/v1/models/pricing?endpoint_id="+url.QueryEscape(probe), nil, nil)
}

func (p *Provider) Info(context.Context) (*engineapi.Info, error) {
	return &engineapi.Info{Version: "fal.ai", APIVersion: engineapi.APIVersion, Stages: map[string]string{},
		System: map[string]any{"vendor": "fal.ai"}}, nil
}

type catalogModel struct {
	EndpointID string         `json:"endpoint_id"`
	Metadata   map[string]any `json:"metadata"`
	OpenAPI    map[string]any `json:"openapi"`
}

type catalogPage struct {
	Models     []catalogModel `json:"models"`
	NextCursor string         `json:"next_cursor"`
	HasMore    bool           `json:"has_more"`
}

func (p *Provider) newEntry(m catalogModel) *entry {
	str := func(k string) string { s, _ := m.Metadata[k].(string); return s }
	e := &entry{Name: str("display_name"), Description: str("description"), Thumbnail: str("thumbnail_url"),
		License: str("license_type")}
	if e.Name == "" {
		e.Name = m.EndpointID
	}
	if m.OpenAPI == nil || m.OpenAPI["error"] != nil {
		e.Spec = Spec{Endpoint: m.EndpointID, Problem: "fal.ai has no API description for it"}
	} else {
		e.Spec = MapSchema(m.EndpointID, m.OpenAPI)
	}
	return e
}

// describe fetches schemas and prices for endpoints, in pages fal allows.
func (p *Provider) describe(ctx context.Context, ids []string) (map[string]*entry, error) {
	out := map[string]*entry{}
	for start := 0; start < len(ids); start += pageSize {
		q := url.Values{"expand": {"openapi-3.0"}}
		for _, id := range ids[start:min(start+pageSize, len(ids))] {
			q.Add("endpoint_id", id)
		}
		var page catalogPage
		if err := p.public(ctx, p.API+"/v1/models?"+q.Encode(), &page); err != nil {
			return nil, err
		}
		for _, m := range page.Models {
			out[m.EndpointID] = p.newEntry(m)
		}
	}
	p.prices(ctx, out)
	return out, nil
}

// prices fills in what each endpoint charges; a failed lookup leaves the price unknown.
func (p *Provider) prices(ctx context.Context, entries map[string]*entry) {
	ids := make([]string, 0, len(entries))
	for id := range entries {
		ids = append(ids, id)
	}
	slices.Sort(ids)
	for start := 0; start < len(ids); start += 50 {
		q := url.Values{}
		for _, id := range ids[start:min(start+50, len(ids))] {
			q.Add("endpoint_id", id)
		}
		var page struct {
			Prices []struct {
				EndpointID string  `json:"endpoint_id"`
				UnitPrice  float64 `json:"unit_price"`
				Unit       string  `json:"unit"`
				Currency   string  `json:"currency"`
			} `json:"prices"`
		}
		if err := p.call(ctx, http.MethodGet, p.API+"/v1/models/pricing?"+q.Encode(), nil, &page); err != nil {
			continue
		}
		for _, pr := range page.Prices {
			if e := entries[pr.EndpointID]; e != nil {
				unit := pr.Unit
				if slices.Contains(perCallUnits, strings.ToLower(unit)) {
					unit = engineapi.PerCall
				}
				e.Price = &engineapi.Price{Amount: pr.UnitPrice, Unit: unit, Currency: pr.Currency}
			}
		}
	}
	// Many 3D endpoints are priced per compute unit, which says nothing of what one generation
	// costs; fal's estimate from past calls does.
	var wg sync.WaitGroup
	for id, e := range entries {
		if e.Price == nil || e.Price.Unit == engineapi.PerCall {
			continue
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			if pr := p.perCall(ctx, id); pr != nil {
				e.Price = pr
			}
		}()
	}
	wg.Wait()
}

// perCallUnits are fal's billing units that mean one generation of an image-to-3D model.
var perCallUnits = []string{"image", "images", "generation", "generations", "request", "requests", "call", "calls"}

// perCall is fal's estimate of one call to an endpoint, or nil when it has none.
func (p *Provider) perCall(ctx context.Context, endpoint string) *engineapi.Price {
	body := map[string]any{"estimate_type": "historical_api_price",
		"endpoints": map[string]any{endpoint: map[string]int{"call_quantity": 1}}}
	var est struct {
		TotalCost float64 `json:"total_cost"`
		Currency  string  `json:"currency"`
	}
	if err := p.call(ctx, http.MethodPost, p.API+"/v1/models/pricing/estimate", body, &est); err != nil || est.TotalCost <= 0 {
		return nil
	}
	return &engineapi.Price{Amount: est.TotalCost, Unit: engineapi.PerCall, Currency: est.Currency}
}

// load describes the enabled endpoints, at most every few minutes.
func (p *Provider) load(ctx context.Context) error {
	p.mu.Lock()
	missing := false
	for _, id := range p.enabled {
		missing = missing || p.entries[id] == nil
	}
	fresh := !missing && time.Since(p.loaded) < stale
	p.mu.Unlock()
	if fresh {
		return nil
	}
	got, err := p.describe(ctx, p.enabled)
	if err != nil {
		return err
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	for id, e := range got {
		p.entries[id] = e
	}
	p.loaded = time.Now()
	return nil
}

var runsOn = "fal.ai"

func (p *Provider) Models(ctx context.Context) ([]engineapi.Model, error) {
	if err := p.load(ctx); err != nil {
		return nil, err
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	out := make([]engineapi.Model, 0, len(p.enabled))
	for _, id := range p.enabled {
		e := p.entries[id]
		if e == nil {
			continue // fal no longer lists it
		}
		out = append(out, e.model())
	}
	return out, nil
}

func (e *entry) model() engineapi.Model {
	rank, recommended := rankOf(e.Endpoint)
	m := engineapi.Model{
		ID: e.Endpoint, Name: e.Name, Family: "fal.ai", Tasks: e.Tasks, Description: e.Description,
		License: engineapi.License{SPDX: "fal.ai " + orDefault(e.License, "terms"), Commercial: e.License == "commercial",
			Restrictions: []string{}, URL: "https://fal.ai/models/" + e.Endpoint},
		Params: map[string]any{}, Requires: map[string]any{},
		Status: "ready", Device: &runsOn, RunsOn: &runsOn, Fit: "hosted", Rank: rank, Recommended: recommended,
		Price: e.Price, Thumbnail: e.Thumbnail, AdapterVersion: "2",
		// The endpoint id names the model version, as a weight revision does.
		Weights: engineapi.Weights{Repo: "fal.ai", Revision: e.Endpoint},
	}
	if e.Layout != nil {
		if views := e.Layout.Views(); len(views) > 1 {
			m.Views = views
		}
		m.ViewsRequired = e.Layout.Required()
	}
	if e.Problem != "" {
		m.Status, m.Device, m.Tasks = "unsupported", nil, []string{}
		m.Description = "Forja cannot use it: " + e.Problem
	}
	return m
}

func orDefault(s, d string) string {
	if s == "" {
		return d
	}
	return s
}

// Starters are the recommended endpoints.
func (p *Provider) Starters(context.Context) ([]string, error) { return RecommendedIDs(), nil }

// Search lists fal's image-to-3D catalog, as Forja could use each model.
func (p *Provider) Search(ctx context.Context, query, cursor string) (*engineapi.CatalogPage, error) {
	q := url.Values{"category": {"image-to-3d"}, "status": {"active"}, "limit": {strconv.Itoa(pageSize)},
		"expand": {"openapi-3.0"}}
	if query != "" {
		q.Set("q", query)
	}
	if cursor != "" {
		q.Set("cursor", cursor)
	}
	var page catalogPage
	if err := p.public(ctx, p.API+"/v1/models?"+q.Encode(), &page); err != nil {
		return nil, err
	}
	entries := map[string]*entry{}
	for _, m := range page.Models {
		entries[m.EndpointID] = p.newEntry(m)
	}
	p.prices(ctx, entries)
	out := &engineapi.CatalogPage{Models: []engineapi.CatalogModel{}}
	if page.HasMore {
		out.NextCursor = page.NextCursor
	}
	// Existing connections keep the user's selection. Surface newly recommended endpoints
	// first, even if fal lists them much later or in a different category.
	ids := make([]string, 0, len(page.Models))
	if query == "" && cursor == "" {
		var missing []string
		for _, id := range RecommendedIDs() {
			if !slices.Contains(p.enabled, id) {
				ids = append(ids, id)
				if entries[id] == nil {
					missing = append(missing, id)
				}
			}
		}
		if len(missing) > 0 {
			extra, _ := p.describe(ctx, missing)
			for _, id := range missing {
				if e := extra[id]; e != nil {
					entries[id] = e
				}
			}
		}
	}
	for _, m := range page.Models {
		if query == "" && !slices.Contains(p.enabled, m.EndpointID) {
			if _, recommended := rankOf(m.EndpointID); recommended {
				continue
			}
		}
		ids = append(ids, m.EndpointID)
	}
	for _, id := range ids {
		e := entries[id]
		if e == nil {
			continue
		}
		model := e.model()
		out.Models = append(out.Models, engineapi.CatalogModel{
			ID: id, Name: e.Name, Description: e.Description, Thumbnail: e.Thumbnail, License: model.License,
			Price: e.Price, Tasks: model.Tasks, Problem: e.Problem, Added: slices.Contains(p.enabled, id),
			Recommended: model.Recommended,
		})
	}
	return out, nil
}

// Check describes one endpoint before it is added, so a model Forja cannot call is refused.
func (p *Provider) Check(ctx context.Context, id string) (engineapi.CatalogModel, error) {
	got, err := p.describe(ctx, []string{id})
	if err != nil {
		return engineapi.CatalogModel{}, err
	}
	e := got[id]
	if e == nil {
		return engineapi.CatalogModel{}, fmt.Errorf("fal.ai has no model %s", id)
	}
	m := e.model()
	return engineapi.CatalogModel{ID: id, Name: e.Name, Description: e.Description, License: m.License, Price: e.Price,
		Tasks: m.Tasks, Problem: e.Problem}, nil
}

// Thumbnail fetches a catalog picture, without the key: they are public files on fal's CDN.
func (p *Provider) Thumbnail(ctx context.Context, raw string) (io.ReadCloser, string, error) {
	u, err := url.Parse(raw)
	if err != nil || !thumbnailHost(u) {
		return nil, "", fmt.Errorf("not a fal.ai picture: %q", raw)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
	if err != nil {
		return nil, "", err
	}
	resp, err := p.http.Do(req)
	if err != nil {
		return nil, "", err
	}
	kind := resp.Header.Get("Content-Type")
	if resp.StatusCode >= 400 || !strings.HasPrefix(kind, "image/") {
		resp.Body.Close()
		return nil, "", fmt.Errorf("fal.ai picture: %s, %s", resp.Status, kind)
	}
	return resp.Body, kind, nil
}

// thumbnailHost is true for the hosts fal serves catalog pictures from. Cleaned paths only,
// so a "/falserverless/../" path cannot reach another bucket.
func thumbnailHost(u *url.URL) bool {
	if u.Scheme != "https" || u.User != nil || path.Clean(u.Path) != u.Path {
		return false
	}
	h := u.Hostname()
	return h == "fal.media" || strings.HasSuffix(h, ".fal.media") ||
		(h == "storage.googleapis.com" && strings.HasPrefix(u.Path, "/falserverless/"))
}

// Run calls each stage's endpoint in turn: inputs go inline, the mesh comes back into the store.
func (p *Provider) Run(ctx context.Context, req engineapi.RunRequest, events chan<- engineapi.Event) (*engineapi.Run, error) {
	if err := p.load(ctx); err != nil {
		return nil, err
	}
	id := "fal-" + hosted.RandomID()
	return hosted.Stages(ctx, id, req, events, func(s engineapi.StageSpec, produced map[string]string) (string, error) {
		return p.runStage(ctx, id, req.Seed, s, produced, events)
	}), nil
}

func (p *Provider) runStage(ctx context.Context, runID string, seed int, s engineapi.StageSpec,
	produced map[string]string, events chan<- engineapi.Event,
) (string, error) {
	p.mu.Lock()
	e := p.entries[s.Model]
	p.mu.Unlock()
	if e == nil {
		return "", fmt.Errorf("%s is not one of the fal.ai models added to Forja", s.Model)
	}
	if e.Problem != "" {
		return "", fmt.Errorf("Forja cannot call %s: %s", e.Name, e.Problem)
	}
	body := map[string]any{}
	for k, v := range e.Fixed {
		body[k] = v
	}
	if e.Seed != "" {
		body[e.Seed] = seed
	}
	images := map[string]string{} // view -> data URI
	for i, in := range s.Inputs {
		if id, ok := strings.CutPrefix(in, "stage:"); ok {
			in = produced[id]
		}
		input, err := hosted.ReadInput(p.st, in)
		if err != nil {
			return "", err
		}
		view := "front"
		if i < len(s.Views) && s.Views[i] != "" {
			view = s.Views[i]
		}
		switch {
		case input.Kind == "image":
			images[view] = input.DataURI()
		case input.Kind == "mesh" && e.Mesh != "":
			body[e.Mesh] = input.DataURI()
		}
	}
	if images["front"] == "" {
		return "", fmt.Errorf("stage %s has no image for %s", s.ID, e.Name)
	}
	for _, v := range e.Layout.Required() {
		if images[v] == "" {
			return "", fmt.Errorf("%s needs the %s view; add it to the job", e.Name, v)
		}
	}
	e.Layout.Fill(body, images)
	if e.Mesh != "" && body[e.Mesh] == nil {
		return "", fmt.Errorf("stage %s has no mesh for %s", s.ID, e.Name)
	}

	var sub struct {
		RequestID   string `json:"request_id"`
		StatusURL   string `json:"status_url"`
		ResponseURL string `json:"response_url"`
		CancelURL   string `json:"cancel_url"`
	}
	submit := func() error { return p.call(ctx, http.MethodPost, p.Queue+"/"+e.Endpoint, body, &sub) }
	if err := again(ctx, unsent, submit); err != nil {
		return "", err
	}
	if err := p.ours(sub.StatusURL, sub.ResponseURL, sub.CancelURL); err != nil {
		return "", err
	}
	p.mu.Lock()
	p.cancels[runID] = sub.CancelURL
	p.mu.Unlock()
	defer func() {
		p.mu.Lock()
		delete(p.cancels, runID)
		p.mu.Unlock()
	}()
	g := &progress{events: events, stage: s.ID}
	if err := p.wait(ctx, sub.StatusURL, g); err != nil {
		if !g.done {
			// It may still be queued or running, whatever stopped Forja following it.
			p.cancel(sub.CancelURL)
		}
		// fal bills a request once its model takes it, and cancels only one still in its queue.
		if g.started {
			hosted.Billed(events, s.ID, nil)
		}
		return "", err
	}
	// From here the generation is paid for, whatever becomes of its result.
	hosted.Billed(events, s.ID, nil)
	var result map[string]any
	fetch := func() error { return p.call(ctx, http.MethodGet, sub.ResponseURL, nil, &result) }
	if err := again(ctx, func(err error) bool { return hosted.Transient(ctx, err) }, fetch); err != nil {
		return "", err
	}
	fileURL, _ := dig(result, append(strings.Split(e.Output, "."), "url")...).(string)
	if fileURL == "" {
		return "", fmt.Errorf("%s returned no mesh in %s", e.Name, e.Output)
	}
	return p.fetchMesh(ctx, fileURL, e.Name)
}

// ours checks that the addresses fal.ai answered a submission with are on its queue's host:
// they get the API key.
func (p *Provider) ours(status, response, cancel string) error {
	base, err := url.Parse(p.Queue)
	if err != nil {
		return err
	}
	for i, raw := range []string{status, response, cancel} {
		if raw == "" && i == 2 {
			continue // without one the request cannot be cancelled, which only costs money
		}
		u, err := url.Parse(raw)
		if err != nil || raw == "" || u.Scheme != base.Scheme || u.Host != base.Host || u.User != nil {
			return fmt.Errorf("fal.ai answered the submission with an unexpected address %q", raw)
		}
	}
	return nil
}

var errTooLong = errors.New("fal.ai did not finish the generation in time")

type queueStatus struct {
	Status        string `json:"status"`
	QueuePosition *int   `json:"queue_position"`
	Error         string `json:"error"`
	Logs          []struct {
		Message string `json:"message"`
	} `json:"logs"`
}

// progress turns a request's status into what the job shows, once per change.
type progress struct {
	events        chan<- engineapi.Event
	stage         string
	last          string
	started, done bool
}

func (g *progress) saw(ctx context.Context, st queueStatus) {
	msg := ""
	switch st.Status {
	case "IN_QUEUE":
		msg = "Waiting in fal.ai's queue"
		if st.QueuePosition != nil {
			msg = fmt.Sprintf("Waiting in fal.ai's queue, position %d", *st.QueuePosition+1)
		}
	case "IN_PROGRESS", "COMPLETED":
		g.started, g.done = true, st.Status == "COMPLETED"
		msg = "Running on fal.ai"
	}
	if msg != "" && msg != g.last {
		g.last = msg
		hosted.Emit(ctx, g.events, "stage.log", map[string]any{"stage": g.stage, "message": msg})
	}
}

// wait follows a request until it completes. fal streams its status; polling takes over when
// the stream drops or goes quiet, and rides out a few failed polls in a row. g says what fal
// showed of it: whether the model began on it (fal bills it from then, even when it is
// cancelled) and whether fal finished it, well or not.
func (p *Provider) wait(ctx context.Context, statusURL string, g *progress) error {
	ctx, cancel := context.WithTimeoutCause(ctx, maxWait, errTooLong)
	defer cancel()
	if done, err := p.stream(ctx, statusURL, g); done {
		return err
	}
	misses := 0
	for delay := retryBase; ; delay = min(delay*2, pollMax) {
		if ctx.Err() != nil {
			return context.Cause(ctx)
		}
		var st queueStatus
		err := p.call(ctx, http.MethodGet, statusURL+"?logs=1", nil, &st)
		switch {
		case err == nil:
			misses = 0
			g.saw(ctx, st)
			if st.Status == "COMPLETED" {
				return completed(st)
			}
		case ctx.Err() != nil:
			return context.Cause(ctx)
		case hosted.Transient(ctx, err) && misses+1 < failures:
			misses++
		default:
			return err
		}
		select {
		case <-ctx.Done():
			return context.Cause(ctx)
		case <-time.After(delay):
		}
	}
}

func completed(st queueStatus) error {
	if st.Error != "" {
		return errors.New(st.Error)
	}
	return nil
}

// stream reads the status stream until the request completes (done), the stream ends, or it
// stays silent for streamIdle: a connection that hangs would otherwise hold the job forever.
func (p *Provider) stream(ctx context.Context, statusURL string, g *progress) (bool, error) {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, statusURL+"/stream?logs=1", nil)
	if err != nil {
		return false, err
	}
	req.Header.Set("Authorization", "Key "+p.key)
	idle := time.AfterFunc(streamIdle, cancel)
	defer idle.Stop()
	resp, err := p.http.Do(req)
	if err != nil {
		return false, err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		return false, fmt.Errorf("status stream: %s", resp.Status)
	}
	sc := bufio.NewScanner(resp.Body)
	sc.Buffer(make([]byte, 64*1024), 4<<20)
	for sc.Scan() {
		idle.Reset(streamIdle)
		line, ok := strings.CutPrefix(sc.Text(), "data:")
		if !ok {
			continue
		}
		var st queueStatus
		if json.Unmarshal([]byte(strings.TrimSpace(line)), &st) != nil {
			continue
		}
		g.saw(ctx, st)
		if st.Status == "COMPLETED" {
			return true, completed(st)
		}
	}
	return false, sc.Err()
}

func (p *Provider) cancel(cancelURL string) {
	if cancelURL == "" {
		return
	}
	ctx, done := context.WithTimeout(context.Background(), 10*time.Second)
	defer done()
	_ = p.call(ctx, http.MethodPut, cancelURL, nil, nil)
}

func (p *Provider) Cancel(_ context.Context, runID string) error {
	p.mu.Lock()
	u := p.cancels[runID]
	p.mu.Unlock()
	p.cancel(u)
	return nil
}

// fetchMesh downloads a result file into the store, trying again when the transfer fails: the
// generation is paid for by now. It is a public link, so the key stays home.
func (p *Provider) fetchMesh(ctx context.Context, fileURL, model string) (string, error) {
	var ref string
	err := again(ctx, func(err error) bool { return hosted.Transient(ctx, err) }, func() error {
		var err error
		ref, err = hosted.DownloadMesh(ctx, p.http, p.st, fileURL, model)
		return err
	})
	return ref, err
}

var _ provider.Provider = (*Provider)(nil)
