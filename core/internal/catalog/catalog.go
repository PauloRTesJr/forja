// Package catalog remembers what each provider runs: its built-in stage versions and its
// models. Presets are resolved against it, and the answers survive restarts, so the Generate
// screen knows what is installed without starting the local engine.
package catalog

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"reflect"
	"sync"
	"time"

	"forja/internal/engineapi"
	"forja/internal/provider"
)

// Entry is one provider's answer.
type Entry struct {
	Stages map[string]string `json:"stages"`
	// Unavailable is why the provider runs no built-in of a stage type it knows.
	Unavailable map[string]string `json:"unavailable,omitempty"`
	Models      []engineapi.Model `json:"models"`
	System      map[string]any    `json:"system,omitempty"`
	At          time.Time         `json:"at"`
	// Live marks answers given in this session; remembered ones only describe what is
	// installed until the provider answers again.
	Live bool `json:"-"`
	// from is the provider that answered. A new key or another model puts a new one in its
	// place, and what the old one said a moment ago no longer spares asking.
	from provider.Provider
}

// Model returns the entry's model by id.
func (e *Entry) Model(id string) (engineapi.Model, bool) {
	for _, m := range e.Models {
		if m.ID == id {
			return m, true
		}
	}
	return engineapi.Model{}, false
}

// Store persists entries; the library database implements it.
type Store interface {
	SaveCatalog(ctx context.Context, provider string, entry []byte) error
	Catalogs(ctx context.Context) (map[string][]byte, error)
	ForgetCatalog(ctx context.Context, provider string) error
}

type Catalog struct {
	providers *provider.Registry
	store     Store
	// idle reports a provider that asking would start (the local engine while it is stopped).
	idle func(id string) bool
	// changed is told when a provider's models differ from what was remembered.
	changed func(id string)

	mu   sync.Mutex
	last map[string]*Entry
	// failed is when each provider last could not answer, and how.
	failed map[string]failure
}

type failure struct {
	err  error
	at   time.Time
	from provider.Provider
}

// fresh is how long an answer serves repeated questions without asking again, a failure to
// answer included: resolving a list of presets asks about a provider once per stage, and a
// computer that is switched off takes seconds to not answer each time.
const fresh = 5 * time.Second

func New(providers *provider.Registry, store Store, idle func(id string) bool, changed func(id string)) *Catalog {
	c := &Catalog{providers: providers, store: store, idle: idle, changed: changed, last: map[string]*Entry{},
		failed: map[string]failure{}}
	if idle == nil {
		c.idle = func(string) bool { return false }
	}
	if changed == nil {
		c.changed = func(string) {}
	}
	if raw, err := store.Catalogs(context.Background()); err == nil {
		for id, b := range raw {
			var e Entry
			if json.Unmarshal(b, &e) == nil {
				c.last[id] = &e
			}
		}
	}
	return c
}

// Ask asks the provider now and remembers the answer.
func (c *Catalog) Ask(ctx context.Context, id string) (*Entry, error) {
	p, ok := c.providers.Get(id)
	if !ok {
		return nil, fmt.Errorf("provider %q is not configured", id)
	}
	info, err := p.Info(ctx)
	if err != nil {
		return nil, c.fail(ctx, p, fmt.Errorf("provider %s did not say what it runs: %w", id, err))
	}
	models, err := p.Models(ctx)
	if err != nil {
		return nil, c.fail(ctx, p, fmt.Errorf("provider %s did not list its models: %w", id, err))
	}
	e := &Entry{Stages: info.Stages, Unavailable: info.Unavailable, Models: models, System: info.System,
		At: time.Now(), Live: true, from: p}
	c.mu.Lock()
	if !c.current(p) {
		c.mu.Unlock()
		return e, nil
	}
	prev := c.last[id]
	c.last[id] = e
	delete(c.failed, id)
	c.mu.Unlock()
	if raw, err := json.Marshal(e); err == nil {
		_ = c.store.SaveCatalog(context.WithoutCancel(ctx), id, raw)
	}
	// The built-ins it runs count too: installing Blender makes its stages runnable there.
	if prev == nil || !reflect.DeepEqual(prev.Models, e.Models) || !maps.Equal(prev.Stages, e.Stages) ||
		!maps.Equal(prev.Unavailable, e.Unavailable) {
		c.changed(id)
	}
	return e, nil
}

// fail remembers that a provider could not answer, unless it was the caller who gave up.
func (c *Catalog) fail(ctx context.Context, p provider.Provider, err error) error {
	if ctx.Err() == nil {
		c.mu.Lock()
		if c.current(p) {
			c.failed[p.ID()] = failure{err, time.Now(), p}
		}
		c.mu.Unlock()
	}
	return err
}

// current reports whether p is still the provider under its ID: one that was replaced or removed
// while it answered does not say what runs now.
func (c *Catalog) current(p provider.Provider) bool {
	now, ok := c.providers.Get(p.ID())
	return ok && now == p
}

// Get answers from memory when the provider is idle or was asked a moment ago, and asks it
// otherwise. A provider that cannot answer is described by its last answer, if any.
// One that could not answer a moment ago is not asked again yet.
func (c *Catalog) Get(ctx context.Context, id string) (*Entry, error) {
	c.mu.Lock()
	last, failed := c.last[id], c.failed[id]
	c.mu.Unlock()
	if last != nil && (c.idle(id) || (last.Live && time.Since(last.At) < fresh && c.current(last.from))) {
		return last, nil
	}
	if failed.err != nil && time.Since(failed.at) < fresh && c.current(failed.from) {
		if last != nil {
			return last, nil
		}
		return nil, failed.err
	}
	e, err := c.Ask(ctx, id)
	if err != nil && last != nil {
		return last, nil
	}
	return e, err
}

// Last returns the remembered answer, from this session or an earlier one.
func (c *Catalog) Last(id string) (*Entry, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	e, ok := c.last[id]
	return e, ok
}

// Forget drops a provider that was removed.
func (c *Catalog) Forget(id string) {
	c.mu.Lock()
	delete(c.last, id)
	delete(c.failed, id)
	c.mu.Unlock()
	_ = c.store.ForgetCatalog(context.Background(), id)
	c.changed(id)
}
