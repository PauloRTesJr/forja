// Package openrouter is a model hub provider: 3D models reached through OpenRouter's 3D
// Generation API with one API key and billed per generation (docs/decisions.md, decision 54).
//
// The API is an alpha (https://openrouter.ai/docs/guides/overview/multimodal/3d-generation).
// Its model list says what each model takes, so a new model needs no code. A generation is
// submitted, polled until it ends, and downloaded into the core's store, so runs share the store.
package openrouter

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	_ "image/jpeg" // sizes of the images sent
	_ "image/png"
	"io"
	"net/http"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"forja/internal/engineapi"
	"forja/internal/provider"
	"forja/internal/provider/hosted"
	"forja/internal/store"
)

// Vendor is the config value that selects this provider: kind = "api", vendor = "openrouter".
const Vendor = "openrouter"

// APIBase is the 3D API's address; tests point it at a fake server.
var APIBase = "https://openrouter.ai/api/alpha/3d"

const (
	stale = 10 * time.Minute
	// callTimeout bounds one request; a submission carries its images inline.
	callTimeout = 2 * time.Minute
	// failures is how many transient errors in a row one request survives.
	failures = 5
	// pollMisses is how many polls in a row may fail, five minutes of them: the generation goes
	// on and is charged whether or not Forja follows it.
	pollMisses = 60
)

// Waits that tests shorten: the first pause before a retry, the pause between polls (the API has
// no stream, and asks for 5 to 10 seconds), and how long one generation may take. OpenRouter
// itself fails a generation after 30 minutes, then may take a little longer to store a last one.
var (
	retryBase = time.Second
	pollEvery = 5 * time.Second
	maxWait   = 40 * time.Minute
)

type Provider struct {
	id      string
	key     string
	enabled []string
	st      *store.Store
	// API is the 3D API's base URL; tests point it at a fake.
	API string
	// calls never follows a redirect, which would carry the key along; files does, without it.
	calls, files *http.Client

	mu      sync.Mutex
	entries map[string]*entry
	loaded  time.Time
}

func New(id, key string, models []string, st *store.Store) *Provider {
	transport := &http.Transport{Proxy: http.ProxyFromEnvironment, MaxIdleConnsPerHost: 4, IdleConnTimeout: 90 * time.Second}
	return &Provider{
		id: id, key: key, enabled: models, st: st, API: APIBase,
		calls: &http.Client{Transport: transport, CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		}},
		files:   &http.Client{Transport: transport},
		entries: map[string]*entry{},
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

// Cancel does nothing: the API cannot stop a generation it accepted. The end of the run's
// context stops Forja following it.
func (p *Provider) Cancel(context.Context, string) error { return nil }

// Health checks the key with a call that costs nothing: the model list, which needs one.
func (p *Provider) Health(ctx context.Context) error {
	_, err := p.list(ctx)
	return err
}

func (p *Provider) Info(context.Context) (*engineapi.Info, error) {
	return &engineapi.Info{Version: "OpenRouter", APIVersion: engineapi.APIVersion, Stages: map[string]string{},
		System: map[string]any{"vendor": "OpenRouter"}}, nil
}

// call sends one request with the key and returns where the answer redirects to, if it does.
func (p *Provider) call(ctx context.Context, method, rawURL string, body, out any) (string, error) {
	var r io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			return "", err
		}
		r = bytes.NewReader(raw)
	}
	ctx, cancel := context.WithTimeout(ctx, callTimeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, method, rawURL, r)
	if err != nil {
		return "", err
	}
	req.Header.Set("Authorization", "Bearer "+p.key)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := p.calls.Do(req)
	if err != nil {
		return "", fmt.Errorf("cannot reach OpenRouter: %w", err)
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if resp.StatusCode >= 400 {
		return "", &hosted.HTTPError{Status: resp.StatusCode, Msg: refusal(resp.StatusCode, raw)}
	}
	if err != nil {
		return "", fmt.Errorf("reading OpenRouter's answer: %w", err)
	}
	if resp.StatusCode >= 300 {
		to, err := resp.Location()
		if err != nil {
			return "", fmt.Errorf("OpenRouter answered %s without an address", resp.Status)
		}
		return to.String(), nil
	}
	if out != nil {
		if err := json.Unmarshal(raw, out); err != nil {
			return "", fmt.Errorf("reading OpenRouter's answer: %w", err)
		}
	}
	return "", nil
}

// refusal words an error status for people, with what OpenRouter said of it.
func refusal(status int, raw []byte) string {
	why := problemOf(raw)
	switch status {
	case http.StatusUnauthorized:
		return "OpenRouter refused the API key"
	case http.StatusPaymentRequired:
		return "OpenRouter needs more credits, or the key's spending limit is reached: " + why
	case http.StatusForbidden:
		// Not only a bad key: also one kept to a data region, or a workspace's policy.
		return "OpenRouter does not let this key do that: " + why
	}
	return fmt.Sprintf("OpenRouter answered %d: %s", status, why)
}

func problemOf(raw []byte) string {
	var doc struct {
		Detail string `json:"detail"`
		Title  string `json:"title"`
		Error  struct {
			Message string `json:"message"`
		} `json:"error"`
	}
	if json.Unmarshal(raw, &doc) == nil {
		for _, s := range []string{doc.Detail, doc.Error.Message, doc.Title} {
			if s != "" {
				return s
			}
		}
	}
	text := strings.TrimSpace(string(raw[:min(len(raw), 300)]))
	if text == "" {
		return "no reason given"
	}
	return text
}

// list fetches the models the key can use, newest first.
func (p *Provider) list(ctx context.Context) ([]*entry, error) {
	var page struct {
		Data []listed `json:"data"`
	}
	if _, err := p.call(ctx, http.MethodGet, p.API+"/models", nil, &page); err != nil {
		return nil, err
	}
	slices.SortStableFunc(page.Data, func(a, b listed) int { return int(b.Created - a.Created) })
	out := make([]*entry, len(page.Data))
	for i, m := range page.Data {
		out[i] = newEntry(m)
		// OpenRouter ranks nothing: a newer model goes before an older one.
		out[i].Rank = len(page.Data) - i
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	p.entries = map[string]*entry{}
	for _, e := range out {
		p.entries[e.ID] = e
	}
	p.loaded = time.Now()
	return out, nil
}

// load lists the models, at most every few minutes.
func (p *Provider) load(ctx context.Context) error {
	p.mu.Lock()
	fresh := time.Since(p.loaded) < stale
	p.mu.Unlock()
	if fresh {
		return nil
	}
	_, err := p.list(ctx)
	return err
}

func (p *Provider) entry(id string) *entry {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.entries[id]
}

func (p *Provider) Models(ctx context.Context) ([]engineapi.Model, error) {
	if err := p.load(ctx); err != nil {
		return nil, err
	}
	out := make([]engineapi.Model, 0, len(p.enabled))
	for _, id := range p.enabled {
		if e := p.entry(id); e != nil { // nil when OpenRouter no longer lists it
			out = append(out, e.model())
		}
	}
	return out, nil
}

// Starters are all the models Forja can use: OpenRouter lists few.
func (p *Provider) Starters(ctx context.Context) ([]string, error) {
	entries, err := p.list(ctx)
	if err != nil {
		return nil, err
	}
	var out []string
	for _, e := range entries {
		if e.Problem == "" {
			out = append(out, e.ID)
		}
	}
	if len(out) == 0 {
		return nil, errors.New("OpenRouter lists no image-to-3D model Forja can use with this key")
	}
	return out, nil
}

// Search lists OpenRouter's 3D models, as Forja could use each. They fit on one page.
func (p *Provider) Search(ctx context.Context, query, _ string) (*engineapi.CatalogPage, error) {
	entries, err := p.list(ctx)
	if err != nil {
		return nil, err
	}
	words := strings.Fields(strings.ToLower(query))
	out := &engineapi.CatalogPage{Models: []engineapi.CatalogModel{}}
	for _, e := range entries {
		text := strings.ToLower(e.ID + " " + e.Name + " " + e.Description)
		if slices.ContainsFunc(words, func(w string) bool { return !strings.Contains(text, w) }) {
			continue
		}
		out.Models = append(out.Models, e.catalog(slices.Contains(p.enabled, e.ID)))
	}
	return out, nil
}

// Check describes one model before it is added, so a model Forja cannot call is refused.
func (p *Provider) Check(ctx context.Context, id string) (engineapi.CatalogModel, error) {
	if _, err := p.list(ctx); err != nil {
		return engineapi.CatalogModel{}, err
	}
	e := p.entry(id)
	if e == nil {
		return engineapi.CatalogModel{}, fmt.Errorf("OpenRouter has no 3D model %s for this key", id)
	}
	return e.catalog(slices.Contains(p.enabled, id)), nil
}

// Thumbnail has nothing to fetch: OpenRouter's list has no pictures.
func (p *Provider) Thumbnail(context.Context, string) (io.ReadCloser, string, error) {
	return nil, "", errors.New("OpenRouter has no pictures of its models")
}

// Run sends each stage's images to its model in turn: the mesh comes back into the store.
func (p *Provider) Run(ctx context.Context, req engineapi.RunRequest, events chan<- engineapi.Event) (*engineapi.Run, error) {
	if err := p.load(ctx); err != nil {
		return nil, err
	}
	id := "openrouter-" + hosted.RandomID()
	return hosted.Stages(ctx, id, req, events, func(s engineapi.StageSpec, produced map[string]string) (string, error) {
		return p.runStage(ctx, req.Seed, s, produced, events)
	}), nil
}

func (p *Provider) runStage(ctx context.Context, seed int, s engineapi.StageSpec, produced map[string]string,
	events chan<- engineapi.Event,
) (string, error) {
	e := p.entry(s.Model)
	if e == nil {
		return "", fmt.Errorf("%s is not one of OpenRouter's 3D models for this key", s.Model)
	}
	if e.Problem != "" {
		return "", fmt.Errorf("Forja cannot call %s: %s", e.Name, e.Problem)
	}
	images := map[string]hosted.Input{} // by view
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
		if input.Kind == "image" {
			images[view] = input
		}
	}
	if images["front"].Raw == nil {
		return "", fmt.Errorf("stage %s has no image for %s", s.ID, e.Name)
	}
	body, err := e.request(images, seed)
	if err != nil {
		return "", err
	}

	var sub struct {
		PollingURL string `json:"polling_url"`
	}
	// Any other failure may have left a generation that is billed, so it is not sent again.
	unsent := func(err error) bool {
		var he *hosted.HTTPError
		return hosted.NeverSent(err) || (errors.As(err, &he) && he.Status == http.StatusTooManyRequests)
	}
	err = p.again(ctx, unsent, func() error {
		_, err := p.call(ctx, http.MethodPost, p.API, body, &sub)
		return err
	})
	if err != nil {
		return "", err
	}
	if err := p.ours(sub.PollingURL); err != nil {
		hosted.Billed(events, s.ID, nil)
		return "", err
	}
	job, err := p.wait(ctx, sub.PollingURL, s.ID, events)
	if err != nil {
		// Whatever stopped Forja following it, OpenRouter goes on and charges once it succeeds.
		hosted.Billed(events, s.ID, nil)
		return "", err
	}
	if job.Status == "failed" { // never charged
		return "", fmt.Errorf("%s failed on OpenRouter: %s", e.Name, orDefault(job.Error, "no reason given"))
	}
	var cost *float64
	if job.Usage != nil {
		cost = &job.Usage.Cost
	}
	hosted.Billed(events, s.ID, cost)
	if job.Status == "expired" {
		return "", fmt.Errorf("OpenRouter no longer keeps the mesh %s made", e.Name)
	}
	if len(job.URLs) == 0 {
		return "", fmt.Errorf("%s finished, but OpenRouter does not let this key download its mesh", e.Name)
	}
	return p.fetchMesh(ctx, job.URLs[0], e.Name)
}

func (p *Provider) again(ctx context.Context, retryable func(error) bool, fn func() error) error {
	return hosted.Retry{Base: retryBase, Max: pollEvery, Tries: failures}.Do(ctx, retryable, fn)
}

// ours checks that an address OpenRouter answered with is on the API's host: it gets the key.
func (p *Provider) ours(raw string) error {
	base, err := url.Parse(p.API)
	if err != nil {
		return err
	}
	u, err := url.Parse(raw)
	if err != nil || raw == "" || u.Scheme != base.Scheme || u.Host != base.Host || u.User != nil {
		return fmt.Errorf("OpenRouter answered with an unexpected address %q", raw)
	}
	return nil
}

// job is a generation as polling it shows.
type job struct {
	Status string `json:"status"` // queued | in_progress | completed | failed | expired
	Detail string `json:"status_detail"`
	Error  string `json:"error"`
	Usage  *struct {
		Cost float64 `json:"cost"`
	} `json:"usage"`
	URLs []string `json:"unsigned_urls"`
}

func (j job) note() string {
	switch {
	case j.Status == "queued":
		return "Waiting in OpenRouter's queue"
	case j.Detail == "finalizing":
		return "OpenRouter is storing the mesh"
	case j.Status == "in_progress":
		return "Running on OpenRouter"
	}
	return ""
}

var errTooLong = errors.New("OpenRouter did not finish the generation in time")

// wait polls a generation until it ends, well or not, telling the job each change it shows. It
// rides out a few failed polls in a row.
func (p *Provider) wait(ctx context.Context, pollURL, stage string, events chan<- engineapi.Event) (*job, error) {
	ctx, cancel := context.WithTimeoutCause(ctx, maxWait, errTooLong)
	defer cancel()
	misses, last := 0, ""
	for {
		var j job
		_, err := p.call(ctx, http.MethodGet, pollURL, nil, &j)
		switch {
		case err == nil:
			misses = 0
			if slices.Contains([]string{"completed", "failed", "expired"}, j.Status) {
				return &j, nil
			}
			if note := j.note(); note != "" && note != last {
				last = note
				hosted.Emit(ctx, events, "stage.log", map[string]any{"stage": stage, "message": note})
			}
		case ctx.Err() != nil:
			return nil, context.Cause(ctx)
		case hosted.Transient(ctx, err) && misses+1 < pollMisses:
			misses++
		default:
			return nil, err
		}
		select {
		case <-ctx.Done():
			return nil, context.Cause(ctx)
		case <-time.After(pollEvery):
		}
	}
}

// fetchMesh downloads a finished generation, trying again when the transfer fails: it is paid
// for by now. The key gets a signed link, asked for each time as one lives briefly; the link
// itself is fetched without the key.
func (p *Provider) fetchMesh(ctx context.Context, contentURL, model string) (string, error) {
	if err := p.ours(contentURL); err != nil {
		return "", err
	}
	var ref string
	err := p.again(ctx, func(err error) bool { return hosted.Transient(ctx, err) }, func() error {
		link, err := p.call(ctx, http.MethodGet, contentURL, nil, nil)
		if err != nil {
			return err
		}
		if link == "" {
			return hosted.Permanent{Err: errors.New("OpenRouter gave no link to the mesh")}
		}
		ref, err = hosted.DownloadMesh(ctx, p.files, p.st, link, model)
		return err
	})
	return ref, err
}

// size is an image's width and height, 0 when its format is not one Go reads.
func size(raw []byte) (w, h int) {
	c, _, err := image.DecodeConfig(bytes.NewReader(raw))
	if err != nil {
		return 0, 0
	}
	return c.Width, c.Height
}

func orDefault(s, d string) string {
	if s == "" {
		return d
	}
	return s
}

func usd(s string) (float64, bool) {
	v, err := strconv.ParseFloat(s, 64)
	return v, err == nil && v > 0
}

var (
	_ provider.Provider = (*Provider)(nil)
	_ provider.Hub      = (*Provider)(nil)
)
