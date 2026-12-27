// Package hosted is what the providers of hosted models (fal.ai, OpenRouter) share: errors that
// say whether to try again, inputs sent inline, and results downloaded into the core's store.
package hosted

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"time"

	"forja/internal/engineapi"
	"forja/internal/store"
)

const (
	maxMesh = 2 << 30
	// downloadTimeout bounds one download of a result file.
	downloadTimeout = 10 * time.Minute
)

// HTTPError is a vendor answering with an error status.
type HTTPError struct {
	Status int
	Msg    string
}

func (e *HTTPError) Error() string { return e.Msg }

// StatusCode tells the job runner the vendor answered: only a 5xx or no answer at all reads as
// the vendor being down, which may move a stage to another provider.
func (e *HTTPError) StatusCode() int { return e.Status }

// Permanent marks an error that trying again cannot fix, such as a file that is not a GLB.
type Permanent struct{ Err error }

func (e Permanent) Error() string { return e.Err.Error() }
func (e Permanent) Unwrap() error { return e.Err }

// Transient reports an error worth trying again: no answer, a rate limit or a server error.
// A timeout of one request is transient; the end of ctx is not.
func Transient(ctx context.Context, err error) bool {
	if err == nil || ctx.Err() != nil {
		return false
	}
	var pe Permanent
	if errors.As(err, &pe) {
		return false
	}
	var he *HTTPError
	if errors.As(err, &he) {
		return he.Status == http.StatusTooManyRequests || he.Status >= 500
	}
	return !errors.Is(err, context.Canceled)
}

// NeverSent reports a request that failed before it reached the vendor.
func NeverSent(err error) bool {
	var op *net.OpError
	return errors.As(err, &op) && op.Op == "dial"
}

// Retry is how a request is tried again: Base is the first pause, which doubles up to Max, and
// Tries is how many times in a row it may fail.
type Retry struct {
	Base, Max time.Duration
	Tries     int
}

// Do runs fn until it succeeds, fails for good, or fails Tries times in a row, waiting longer
// after each failure.
func (r Retry) Do(ctx context.Context, retryable func(error) bool, fn func() error) error {
	delay := r.Base
	for n := 1; ; n++ {
		err := fn()
		if err == nil || n >= r.Tries || !retryable(err) || ctx.Err() != nil {
			return err
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(delay):
		}
		delay = min(delay*2, r.Max)
	}
}

// Stages runs a request's stages in turn with run, which answers each with its mesh in the
// store, and reports them as an engine would. The first stage that fails ends the run.
func Stages(ctx context.Context, runID string, req engineapi.RunRequest, events chan<- engineapi.Event,
	run func(s engineapi.StageSpec, produced map[string]string) (string, error),
) *engineapi.Run {
	out := &engineapi.Run{ID: runID, Status: "succeeded", Stages: map[string]engineapi.StageState{}}
	produced := map[string]string{}
	for _, s := range req.Stages {
		start := time.Now()
		Emit(ctx, events, "stage.started", map[string]any{"stage": s.ID})
		ref, err := run(s, produced)
		secs := time.Since(start).Seconds()
		if err != nil {
			msg := err.Error()
			status := "failed"
			if ctx.Err() != nil {
				status, msg = "cancelled", "cancelled"
			}
			out.Status, out.Error = status, &msg
			out.Stages[s.ID] = engineapi.StageState{Status: status, Error: &msg, Seconds: &secs}
			Emit(ctx, events, "stage.failed", map[string]any{"stage": s.ID, "error": msg})
			break
		}
		produced[s.ID] = ref
		mesh := engineapi.Output{Hash: ref, Kind: "mesh/glb", Preview: true}
		out.Stages[s.ID] = engineapi.StageState{Status: "succeeded", Outputs: []engineapi.Output{mesh}, Seconds: &secs}
		Emit(ctx, events, "artifact.ready", map[string]any{"stage": s.ID, "hash": ref, "kind": mesh.Kind, "preview": true})
		Emit(ctx, events, "stage.finished", map[string]any{"stage": s.ID, "seconds": secs})
	}
	return out
}

func Emit(ctx context.Context, events chan<- engineapi.Event, typ string, data map[string]any) {
	select {
	case events <- engineapi.Event{Type: typ, Data: data}:
	case <-ctx.Done():
	}
}

// Billed tells the job runner that the vendor charged for a stage, even one that then failed or
// was cancelled. usd is what it said it charged; nil when it did not say, and the stage's price
// is recorded. It is sent whatever the context: the runner reads every event until Run returns.
func Billed(events chan<- engineapi.Event, stage string, usd *float64) {
	data := map[string]any{"stage": stage}
	if usd != nil {
		data["usd"] = *usd
	}
	select {
	case events <- engineapi.Event{Type: "stage.billed", Data: data}:
	case <-time.After(10 * time.Second):
	}
}

// Input is an artifact to send inline, told an image from a mesh by its bytes.
type Input struct {
	Kind, MIME string // Kind is "image" or "mesh"
	Raw        []byte
}

// DataURI is the input as a request carries it.
func (in Input) DataURI() string {
	return "data:" + in.MIME + ";base64," + base64.StdEncoding.EncodeToString(in.Raw)
}

// ReadInput reads an artifact from the store.
func ReadInput(st *store.Store, ref string) (Input, error) {
	f, err := st.Open(ref)
	if err != nil {
		return Input{}, err
	}
	defer f.Close()
	raw, err := io.ReadAll(f)
	if err != nil {
		return Input{}, err
	}
	kind, mime := sniff(raw)
	if kind == "" {
		return Input{}, fmt.Errorf("input %s is neither an image nor a GLB", ref)
	}
	return Input{Kind: kind, MIME: mime, Raw: raw}, nil
}

func sniff(raw []byte) (kind, mime string) {
	switch {
	case bytes.HasPrefix(raw, []byte("\x89PNG")):
		return "image", "image/png"
	case bytes.HasPrefix(raw, []byte{0xFF, 0xD8, 0xFF}):
		return "image", "image/jpeg"
	case len(raw) > 12 && string(raw[:4]) == "RIFF" && string(raw[8:12]) == "WEBP":
		return "image", "image/webp"
	case bytes.HasPrefix(raw, []byte("glTF")):
		return "mesh", "model/gltf-binary"
	}
	return "", ""
}

// DownloadMesh stores the GLB at a public or signed link. No key goes with the request.
func DownloadMesh(ctx context.Context, client *http.Client, st *store.Store, fileURL, model string) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, downloadTimeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, fileURL, nil)
	if err != nil {
		return "", Permanent{err}
	}
	resp, err := client.Do(req)
	if err != nil {
		return "", fmt.Errorf("downloading the mesh from %s: %w", model, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		return "", &HTTPError{resp.StatusCode, fmt.Sprintf("downloading the mesh from %s: %s", model, resp.Status)}
	}
	head := make([]byte, 4)
	n, err := io.ReadFull(resp.Body, head)
	if err != nil && n < len(head) && !errors.Is(err, io.ErrUnexpectedEOF) && !errors.Is(err, io.EOF) {
		return "", fmt.Errorf("downloading the mesh from %s: %w", model, err)
	}
	if string(head[:n]) != "glTF" {
		return "", Permanent{fmt.Errorf("%s returned a file that is not a GLB", model)}
	}
	return st.Put(&capped{r: io.MultiReader(bytes.NewReader(head[:n]), resp.Body), left: maxMesh, model: model})
}

// capped fails a download that grows past maxMesh, rather than storing a cut-off mesh.
type capped struct {
	r     io.Reader
	left  int64
	model string
}

func (c *capped) Read(b []byte) (int, error) {
	if c.left <= 0 {
		if n, err := c.r.Read(make([]byte, 1)); n == 0 && err != nil {
			return 0, err
		}
		return 0, Permanent{fmt.Errorf("%s returned a mesh over %d GB", c.model, maxMesh>>30)}
	}
	if int64(len(b)) > c.left {
		b = b[:c.left]
	}
	n, err := c.r.Read(b)
	c.left -= int64(n)
	return n, err
}

// RandomID names a run.
func RandomID() string {
	b := make([]byte, 6)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}
