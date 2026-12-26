package fal

import (
	"context"
	"path/filepath"
	"strings"
	"testing"

	"forja/internal/engineapi"
	"forja/internal/store"
)

// labeledSchema is shaped like Hunyuan 3D v3.6's: the front in image_url and the side views in
// view_images, a nullable list of {view, image_url} whose views include some Forja lacks.
func labeledSchema(endpoint string) map[string]any {
	in := map[string]any{"type": "object", "required": []any{"image_url"}, "properties": props(
		"image_url", str,
		"enable_pbr", boolean,
		"view_images", map[string]any{"anyOf": []any{
			map[string]any{"type": "array", "maxItems": 7, "items": map[string]any{"$ref": "#/components/schemas/ViewImage"}},
			map[string]any{"type": "null"},
		}},
	)}
	doc := schema(endpoint, in, map[string]any{"type": "object", "properties": props("model_glb", fileRef)})
	doc["components"].(map[string]any)["schemas"].(map[string]any)["ViewImage"] = map[string]any{
		"type": "object", "required": []any{"view", "image_url"}, "properties": props(
			"view", map[string]any{"type": "string", "enum": []any{"back", "left", "right", "top", "bottom", "left_front", "right_front"}},
			"image_url", str,
		)}
	return doc
}

func TestMultiViewSchemasMapEachViewToItsField(t *testing.T) {
	glb := map[string]any{"type": "object", "properties": props("model_glb", fileRef)}
	perView := MapSchema("a/mv", schema("a/mv", map[string]any{"type": "object",
		"required":   []any{"front_image_url", "left_image_url", "back_image_url"},
		"properties": props("front_image_url", str, "back_image_url", str, "left_image_url", str, "right_image_url", str),
	}, glb))
	if perView.Problem != "" || strings.Join(perView.Layout.Required(), ",") != "left,back" {
		t.Fatalf("per view: %+v", perView)
	}
	body := map[string]any{}
	perView.Layout.Fill(body, map[string]string{"front": "F", "right": "R", "top": "T"})
	if len(body) != 2 || body["front_image_url"] != "F" || body["right_image_url"] != "R" {
		t.Fatalf("per view body %v", body)
	}

	list := MapSchema("a/list", schema("a/list", map[string]any{"type": "object", "required": []any{"image_urls"},
		"properties": props("image_urls", map[string]any{"type": "array", "items": str})}, glb))
	if list.Problem != "" || len(list.Layout.Required()) != 0 {
		t.Fatalf("list: %+v", list)
	}
	body = map[string]any{}
	list.Layout.Fill(body, map[string]string{"back": "B", "front": "F", "left": "L"})
	if got, _ := body["image_urls"].([]string); strings.Join(got, ",") != "F,L,B" {
		t.Fatalf("a list sends the front first, then the views in order: %v", body)
	}

	labeled := MapSchema("a/labeled", labeledSchema("a/labeled"))
	if labeled.Problem != "" || len(labeled.Layout.Required()) != 0 || labeled.Fixed["enable_pbr"] != true {
		t.Fatalf("labeled: %+v", labeled)
	}
	body = map[string]any{}
	labeled.Layout.Fill(body, map[string]string{"front": "F"})
	if len(body) != 1 || body["image_url"] != "F" {
		t.Fatalf("without side views the list is left out: %v", body)
	}
	labeled.Layout.Fill(body, map[string]string{"front": "F", "right": "R", "back": "B"})
	items, _ := body["view_images"].([]map[string]string)
	if len(items) != 2 || items[0]["view"] != "back" || items[0]["image_url"] != "B" || items[1]["view"] != "right" {
		t.Fatalf("labeled body %v", body)
	}

	for name, spec := range map[string]Spec{"list": list, "per view": perView, "labeled": labeled} {
		if m := (&entry{Spec: spec, Name: name}).model(); strings.Join(m.Views, ",") != "front,left,back,right" {
			t.Errorf("%s reads every view: %v", name, m.Views)
		}
	}
	if m := (&entry{Spec: perView}).model(); strings.Join(m.ViewsRequired, ",") != "left,back" {
		t.Errorf("per view requires %v", m.ViewsRequired)
	}
}

// A labeled list whose views name none of Forja's cannot carry side views: the endpoint is
// read as taking the front alone.
func TestALabeledListWithoutForjasViewsTakesTheFrontAlone(t *testing.T) {
	doc := labeledSchema("a/top")
	item := doc["components"].(map[string]any)["schemas"].(map[string]any)["ViewImage"].(map[string]any)
	item["properties"].(map[string]any)["view"] = map[string]any{"type": "string", "enum": []any{"top", "bottom"}}
	spec := MapSchema("a/top", doc)
	if spec.Problem != "" || strings.Join(spec.Layout.Views(), ",") != "front" {
		t.Fatalf("%+v", spec)
	}
	if m := (&entry{Spec: spec}).model(); m.Views != nil {
		t.Fatalf("a single-image model lists no views: %v", m.Views)
	}
}

func runFake(t *testing.T, model string) (*Provider, *store.Store, *fakeFal) {
	f := newFake(t)
	st, err := store.Open(filepath.Join(t.TempDir(), "store"))
	if err != nil {
		t.Fatal(err)
	}
	p := New("fal", key, []string{model}, st)
	p.API, p.Queue = f.URL, f.URL
	return p, st, f
}

func TestARunSendsEachViewToItsField(t *testing.T) {
	p, st, f := runFake(t, "fal-ai/fake-mv")
	ctx := context.Background()
	models, err := p.Models(ctx)
	if err != nil || len(models) != 1 || strings.Join(models[0].ViewsRequired, ",") != "back" {
		t.Fatalf("models %+v %v", models, err)
	}
	front, _ := st.PutBytes([]byte("\x89PNG front"))
	back, _ := st.PutBytes([]byte("\x89PNG back"))
	shape := engineapi.StageSpec{ID: "shape", Use: "shape", Model: "fal-ai/fake-mv", Inputs: []string{front}}
	run, err := p.Run(ctx, engineapi.RunRequest{Stages: []engineapi.StageSpec{shape}}, make(chan engineapi.Event, 16))
	if err != nil || run.Status != "failed" || run.Error == nil || !strings.Contains(*run.Error, "needs the back view") {
		t.Fatalf("without its back view: %+v %v", run, err)
	}
	shape.Inputs, shape.Views = []string{front, back}, []string{"front", "back"}
	run, err = p.Run(ctx, engineapi.RunRequest{Stages: []engineapi.StageSpec{shape}}, make(chan engineapi.Event, 16))
	if err != nil || run.Status != "succeeded" {
		t.Fatalf("run %+v %v", run, err)
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	frontURI, _ := f.body["front_image_url"].(string)
	backURI, _ := f.body["back_image_url"].(string)
	if !strings.HasPrefix(frontURI, "data:image/png;base64,") || !strings.HasPrefix(backURI, "data:image/png;base64,") ||
		frontURI == backURI || f.body["left_image_url"] != nil {
		t.Fatalf("body %v", f.body)
	}
}

func TestARunSendsSideViewsAsALabeledList(t *testing.T) {
	p, st, f := runFake(t, "fal-ai/fake-labeled")
	ctx := context.Background()
	models, err := p.Models(ctx)
	if err != nil || len(models) != 1 || strings.Join(models[0].Views, ",") != "front,left,back,right" {
		t.Fatalf("models %+v %v", models, err)
	}
	front, _ := st.PutBytes([]byte("\x89PNG front"))
	left, _ := st.PutBytes([]byte("\x89PNG left"))
	shape := engineapi.StageSpec{ID: "shape", Use: "shape", Model: "fal-ai/fake-labeled",
		Inputs: []string{left, front}, Views: []string{"left", "front"}}
	run, err := p.Run(ctx, engineapi.RunRequest{Stages: []engineapi.StageSpec{shape}}, make(chan engineapi.Event, 16))
	if err != nil || run.Status != "succeeded" {
		t.Fatalf("run %+v %v", run, err)
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	items, _ := f.body["view_images"].([]any)
	item, _ := items[0].(map[string]any)
	frontURI, _ := f.body["image_url"].(string)
	leftURI, _ := item["image_url"].(string)
	if len(items) != 1 || item["view"] != "left" || !strings.HasPrefix(leftURI, "data:image/png;base64,") ||
		!strings.HasPrefix(frontURI, "data:image/png;base64,") || frontURI == leftURI || f.body["enable_pbr"] != true {
		t.Fatalf("body %v", f.body)
	}
}

// Shaped like the schemas Seed3D 3.0 and Meshy T3 Preview publish: a mesh in model_mesh, views in
// nullable fields, and T3's GLB next to files that are not the model.
func TestSeed3DAndT3SchemasMap(t *testing.T) {
	nullable := map[string]any{"anyOf": []any{str, map[string]any{"type": "null"}}}
	on := map[string]any{"type": "boolean", "default": true}
	views := func(kv ...any) map[string]any {
		return props(append(kv, "image_url", str, "back_image_url", nullable, "left_image_url", nullable,
			"right_image_url", nullable, "top_image_url", nullable, "bottom_image_url", nullable)...)
	}
	mesh := map[string]any{"type": "object", "properties": props("model_mesh", fileRef)}

	shape := MapSchema("s/3", schema("s/3", map[string]any{"type": "object", "required": []any{"image_url"},
		"properties": views("texture", on, "face_count", seed)}, mesh))
	if shape.Problem != "" || strings.Join(shape.Tasks, ",") != "shape,texture" || shape.Output != "model_mesh" ||
		shape.Fixed["texture"] != true || len(shape.Layout.Views()) < 4 || len(shape.Layout.Required()) != 0 {
		t.Fatalf("seed3d: %+v", shape)
	}
	paint := MapSchema("s/3t", schema("s/3t", map[string]any{"type": "object", "required": []any{"image_url", "mesh_url"},
		"properties": views("mesh_url", str, "preserve_uv", boolean)}, mesh))
	if paint.Problem != "" || strings.Join(paint.Tasks, ",") != "texture" || paint.Mesh != "mesh_url" ||
		paint.Output != "model_mesh" || len(paint.Layout.Views()) < 4 {
		t.Fatalf("seed3d texture: %+v", paint)
	}
	t3 := MapSchema("m/t3", schema("m/t3", map[string]any{"type": "object", "required": []any{"image_url"},
		"properties": props("image_url", str, "texture_image_url", nullable, "should_texture", on, "enable_pbr", boolean, "enable_rigging", boolean)},
		map[string]any{"type": "object", "properties": props("rigged_character_glb", fileRef, "model_glb", fileRef, "thumbnail", fileRef)}))
	if t3.Problem != "" || strings.Join(t3.Layout.Fields(), ",") != "image_url" || t3.Output != "model_glb" ||
		t3.Fixed["enable_pbr"] != true || t3.Fixed["enable_rigging"] != nil {
		t.Fatalf("t3: %+v", t3)
	}
}
