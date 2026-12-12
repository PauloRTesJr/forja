package config

import (
	"bytes"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestOfflineCatalogCheckOnlyUsesPreview(t *testing.T) {
	isolate(t)
	if _, err := CheckCatalog(t.Context(), true); err == nil || !strings.Contains(err.Error(), "offline-only") {
		t.Fatal(err)
	}
	if err := writeAtomic(CatalogFile(), bundledCatalog); err != nil {
		t.Fatal(err)
	}
	if check, err := CheckCatalog(t.Context(), true); err != nil || check.Available || check.Source != "local file" {
		t.Fatal(check, err)
	}
}

func TestCatalogDownload(t *testing.T) {
	isolate(t)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "" || r.Method != "GET" {
			t.Error("expected anonymous GET")
		}
		if r.URL.Path == "/missing" {
			http.NotFound(w, r)
			return
		}
		w.Write(bundledCatalog)
	}))
	defer srv.Close()
	c, source, err := readCatalog(t.Context(), srv.URL)
	if err != nil || source != "GitHub" || len(c.Fal) == 0 {
		t.Fatal(c, source, err)
	}
	if _, _, err := readCatalog(t.Context(), srv.URL+"/missing"); err == nil {
		t.Fatal("accepted 404")
	}
	srv.Close()
	if _, _, err := readCatalog(t.Context(), srv.URL); err == nil {
		t.Fatal("expected offline error")
	}
}

func TestCatalogPreservesOverridesAndLastGoodData(t *testing.T) {
	dir := isolate(t)
	c := ModelCatalog{Version: 1, Local: Catalog().Local, Fal: []Recommendation{{"hub/one", 32}, {"hub/two", 15}}, Prices: map[string]Price{"test": {USD: 0.72, Per: PerHour}}}
	raw, err := json.Marshal(c)
	if err != nil {
		t.Fatal(err)
	}
	if err := writeAtomic(UserFile(), []byte("[prices.test]\nusd=0.91\n")); err != nil {
		t.Fatal(err)
	}
	if err := writeAtomic(CatalogFile(), raw); err != nil {
		t.Fatal(err)
	}
	noEngine := func([]byte) error { return errors.New("unexpected engine check") }
	out, err := UpdateCatalog(t.Context(), noEngine)
	if err != nil || !out.Changed || out.LocalChanged {
		t.Fatal(out, err)
	}
	if out, err := UpdateCatalog(t.Context(), noEngine); err != nil || out.Changed {
		t.Fatal(out, err)
	}
	prev, _ := os.ReadFile(CatalogCache())
	for _, bad := range [][]byte{
		bytes.Replace(raw, []byte("0.72,"), []byte("-1,"), 1),
		bytes.Replace(raw, []byte("hub/one"), []byte("../oops"), 1),
		bytes.Replace(raw, []byte("32}"), []byte("0}"), 1),
		bytes.Replace(raw, []byte("hub/one"), []byte("hub/two"), 1),
		bytes.Replace(raw, []byte(`"local":[`), []byte(`"local":[{"id":"missing"},`), 1),
		[]byte(`{"version":2}`), []byte(strings.Repeat(" ", maxCatalog+1)), append(bytes.Clone(raw), '!'),
	} {
		if err := writeAtomic(CatalogFile(), bad); err != nil {
			t.Fatal(err)
		}
		if _, err := UpdateCatalog(t.Context(), noEngine); err == nil {
			t.Error("accepted invalid catalog")
		}
		if got, _ := os.ReadFile(CatalogCache()); !bytes.Equal(got, prev) {
			t.Fatal("lost last good catalog")
		}
	}
	// Reload the on-disk copy in a new session.
	t.Setenv("FORJA_CONFIG_DIR", t.TempDir())
	Catalog()
	t.Setenv("FORJA_CONFIG_DIR", filepath.Join(dir, "user"))
	cfg, err := Load("", nil)
	if err != nil || cfg.Prices["test"].USD != 0.91 || Catalog().Prices["test"].USD != 0.72 {
		t.Fatal("default or override lost", err)
	}
}
