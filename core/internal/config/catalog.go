package config

import (
	"bytes"
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"strings"
	"sync"
	"time"

	"forja/internal/paths"
)

//go:embed catalog.json
var bundledCatalog []byte

const catalogURL = "https://raw.githubusercontent.com/PauloRTesJr/forja/main/core/internal/config/catalog.json"
const maxCatalog = 1 << 20

type Recommendation struct {
	ID   string `json:"id"`
	Rank int    `json:"rank"`
}

type ModelCatalog struct {
	Version int              `json:"version"`
	Local   []map[string]any `json:"local"`
	Fal     []Recommendation `json:"fal"`
	Prices  map[string]Price `json:"prices"`
}

func (c *ModelCatalog) priceDefaults() map[string]any {
	out := make(map[string]any, len(c.Prices))
	for id, p := range c.Prices {
		v := map[string]any{"label": p.Label, "usd": p.USD, "per": p.Per}
		if p.ViewsUSD != 0 {
			v["views_usd"] = p.ViewsUSD
		}
		out[id] = v
	}
	return out
}

var catalogID = regexp.MustCompile(`^[a-zA-Z0-9_-][a-zA-Z0-9._-]*(/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)*$`)

func parseCatalog(r io.Reader) (*ModelCatalog, error) {
	raw, err := io.ReadAll(io.LimitReader(r, maxCatalog+1))
	if err != nil {
		return nil, err
	}
	if len(raw) > maxCatalog {
		return nil, errors.New("catalog exceeds 1 MiB")
	}
	var c ModelCatalog
	d := json.NewDecoder(bytes.NewReader(raw))
	d.DisallowUnknownFields()
	if err := d.Decode(&c); err != nil {
		return nil, err
	}
	if d.Decode(new(any)) != io.EOF || c.Version != 1 || c.Local == nil || c.Fal == nil || c.Prices == nil {
		return nil, errors.New("expected one version 1 catalog with local, fal and prices")
	}
	seen := map[string]bool{}
	for _, m := range c.Fal {
		if !catalogID.MatchString(m.ID) || !strings.Contains(m.ID, "/") || seen[m.ID] || m.Rank <= 0 {
			return nil, fmt.Errorf("invalid or duplicate fal recommendation %q", m.ID)
		}
		seen[m.ID] = true
	}
	for id, p := range c.Prices {
		if !catalogID.MatchString(id) || p.USD <= 0 {
			return nil, fmt.Errorf("invalid catalog price %q", id)
		}
	}
	if err := (&Config{Prices: c.Prices}).validatePrices(); err != nil {
		return nil, err
	}
	return &c, nil
}

func CatalogFile() string  { return filepath.Join(paths.ConfigDir(), "catalog.json") }
func CatalogCache() string { return filepath.Join(paths.ConfigDir(), "catalog.cache.json") }

var activeCatalog struct {
	sync.Mutex
	path   string
	data   *ModelCatalog
	cached bool
}

// Catalog returns an immutable snapshot. A refresh replaces it only after the file is durable.
func Catalog() *ModelCatalog {
	path := CatalogCache()
	activeCatalog.Lock()
	defer activeCatalog.Unlock()
	if activeCatalog.path != path {
		var c *ModelCatalog
		if f, err := os.Open(path); err == nil {
			c, _ = parseCatalog(f)
			f.Close()
		}
		activeCatalog.cached = c != nil
		if c == nil {
			var err error
			if c, err = parseCatalog(bytes.NewReader(bundledCatalog)); err != nil {
				panic(err)
			}
		}
		activeCatalog.path, activeCatalog.data = path, c
	}
	return activeCatalog.data
}

// EngineCatalog gives a new engine the same snapshot as the core, including on a first offline run.
func EngineCatalog() (string, error) {
	Catalog()
	activeCatalog.Lock()
	defer activeCatalog.Unlock()
	if !activeCatalog.cached {
		if err := writeAtomic(activeCatalog.path, bundledCatalog); err != nil {
			return "", err
		}
		activeCatalog.cached = true
	}
	return filepath.Abs(activeCatalog.path)
}

func readCatalog(ctx context.Context, url string) (*ModelCatalog, string, error) {
	f, err := os.Open(CatalogFile())
	if err == nil {
		defer f.Close()
		c, err := parseCatalog(f)
		return c, "local file", err
	}
	if !errors.Is(err, os.ErrNotExist) {
		return nil, "local file", err
	}
	if url == "" {
		return nil, "", errors.New("offline-only mode disables remote catalog checks")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return nil, "GitHub", err
	}
	client := http.Client{Timeout: 12 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, err := client.Do(req)
	if err != nil {
		return nil, "GitHub", err
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return nil, "GitHub", fmt.Errorf("catalog download: %s", res.Status)
	}
	c, err := parseCatalog(res.Body)
	return c, "GitHub", err
}

type CatalogUpdate struct {
	Source       string `json:"source"`
	Changed      bool   `json:"changed"`
	LocalChanged bool   `json:"local_changed"`
}

type CatalogCheck struct {
	Source    string `json:"source"`
	Available bool   `json:"available"`
}

// CheckCatalog never writes the cache or starts the engine. Apply checks the latest
// content again, including local parameter ranges and the installed adapters.
func CheckCatalog(ctx context.Context, offline bool) (CatalogCheck, error) {
	url := catalogURL
	if offline {
		url = ""
	}
	c, source, err := readCatalog(ctx, url)
	if err != nil {
		return CatalogCheck{}, err
	}
	return CatalogCheck{Source: source, Available: !reflect.DeepEqual(Catalog(), c)}, nil
}

func UpdateCatalog(ctx context.Context, checkLocal func([]byte) error) (CatalogUpdate, error) {
	c, source, err := readCatalog(ctx, catalogURL)
	result := CatalogUpdate{Source: source}
	if err != nil {
		return result, fmt.Errorf("%s: %w", source, err)
	}
	prev := Catalog()
	if reflect.DeepEqual(prev, c) {
		return result, nil
	}
	result.LocalChanged = !reflect.DeepEqual(prev.Local, c.Local)
	if result.LocalChanged {
		local, err := json.Marshal(c.Local)
		if err != nil {
			return result, err
		}
		if err := checkLocal(local); err != nil {
			return result, err
		}
	}
	if _, err := load("", nil, c); err != nil {
		return result, err
	}
	raw, err := json.Marshal(c)
	if err != nil {
		return result, err
	}
	activeCatalog.Lock()
	defer activeCatalog.Unlock()
	if err := writeAtomic(CatalogCache(), raw); err != nil {
		return result, err
	}
	activeCatalog.data = c
	activeCatalog.cached = true
	result.Changed = true
	return result, nil
}
