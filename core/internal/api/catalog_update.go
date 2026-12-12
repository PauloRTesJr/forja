package api

import (
	"context"
	"net/http"
	"time"

	"forja/internal/config"
	"forja/internal/jobs"
	"forja/internal/localengine"
	"forja/internal/plain"
	"forja/internal/provider"
)

func (s *Server) checkCatalog(w http.ResponseWriter, r *http.Request) {
	cfg, err := s.Config("")
	if err != nil {
		problem(w, 422, plain.Err(err))
		return
	}
	result, err := config.CheckCatalog(r.Context(), cfg.Routing.Policy == "offline-only")
	if err != nil {
		problem(w, 502, plain.Err(err))
		return
	}
	writeJSON(w, 200, result)
}

type CatalogUpdate struct {
	config.CatalogUpdate
	Pending bool `json:"pending"`
}

func (s *Server) updateCatalog(w http.ResponseWriter, r *http.Request) {
	if !s.catalogMu.TryLock() {
		problem(w, 409, "A catalog update is already running.")
		return
	}
	defer s.catalogMu.Unlock()
	ctx, cancel := context.WithTimeout(r.Context(), 60*time.Second)
	defer cancel()
	result, err := config.UpdateCatalog(ctx, func(local []byte) error {
		cfg, err := s.Config("")
		if err != nil {
			return err
		}
		return localengine.CheckCatalog(ctx, cfg, local)
	})
	if err != nil {
		problem(w, 422, "Catalog unchanged. "+plain.Err(err))
		return
	}
	out := CatalogUpdate{CatalogUpdate: result}
	if result.LocalChanged {
		state := s.Engine.Apply()
		out.Pending = state == "pending"
		if state == "restarted" {
			s.Engine.Settle()
		}
		s.Catalog.Forget(jobs.LocalProvider)
	}
	if result.Changed {
		for _, p := range s.Providers.All() {
			if _, ok := p.(provider.Hub); ok {
				s.Catalog.Forget(p.ID())
			}
		}
		s.Hub.Publish(EvModelsChanged, map[string]string{"provider": "all", "catalog": "updated"})
	}
	writeJSON(w, 200, out)
}
