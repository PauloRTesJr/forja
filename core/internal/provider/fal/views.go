package fal

import (
	"slices"
	"strings"

	"forja/internal/engineapi"
)

// A ViewLayout is how one endpoint's request carries a job's images: the front view and any
// side views. Endpoints disagree on this (a field per view, a plain list, a list of labeled
// images), so each way is one layout, found in the schema by its detector in layouts. A model
// that carries views some new way needs a new layout and a line in layouts, nothing else.
type ViewLayout interface {
	// Views are the views it carries, front first, in engineapi.Views order.
	Views() []string
	// Required are the side views it cannot run without.
	Required() []string
	// Fields are the input fields it fills, so a required one is not refused as unknown.
	Fields() []string
	// Fill writes the images (view -> data URI, the front always present) into the body. Views
	// it does not carry are left out.
	Fill(body map[string]any, images map[string]string)
}

// inputSchema is the request body's schema, as a detector reads it.
type inputSchema struct {
	props    map[string]any
	required []string
	schemas  map[string]any
}

func (in inputSchema) typeOf(name string) string { return typeOf(in.props[name], in.schemas) }

// layouts are tried in order and the first that recognizes the schema wins, so a layout that
// also reads the side views comes before one that would take the front alone.
var layouts = []func(inputSchema) ViewLayout{labeledList, imageList, fieldPerView}

func detectLayout(in inputSchema) ViewLayout {
	for _, detect := range layouts {
		if l := detect(in); l != nil {
			return l
		}
	}
	return nil
}

// frontField is the field that takes the front view on its own.
func (in inputSchema) frontField() string {
	for _, name := range append(slices.Clone(imageFields), "front_image_url") {
		if in.typeOf(name) == "string" {
			return name
		}
	}
	return ""
}

// perView names a field per view: image_url (or front_image_url), back_image_url and so on.
// It also covers an endpoint that takes the front alone.
type perView struct {
	front    string
	sides    map[string]string // view -> field
	required []string
}

func fieldPerView(in inputSchema) ViewLayout {
	l := &perView{front: in.frontField(), sides: map[string]string{}}
	if l.front == "" {
		return nil
	}
	for _, v := range engineapi.Views[1:] {
		if name := v + "_image_url"; in.typeOf(name) == "string" {
			l.sides[v] = name
			if slices.Contains(in.required, name) {
				l.required = append(l.required, v)
			}
		}
	}
	return l
}

func (l *perView) Views() []string {
	out := []string{"front"}
	for _, v := range engineapi.Views[1:] {
		if l.sides[v] != "" {
			out = append(out, v)
		}
	}
	return out
}

func (l *perView) Required() []string { return l.required }

func (l *perView) Fields() []string {
	out := []string{l.front}
	for _, f := range l.sides {
		out = append(out, f)
	}
	return out
}

func (l *perView) Fill(body map[string]any, images map[string]string) {
	body[l.front] = images["front"]
	for v, f := range l.sides {
		if uri := images[v]; uri != "" {
			body[f] = uri
		}
	}
}

// list is one field holding every image, the front first and the others after it. The list
// says nothing of which view each image is, so it reads every view.
type list struct{ field string }

func imageList(in inputSchema) ViewLayout {
	if in.typeOf("image_urls") == "array" {
		return &list{field: "image_urls"}
	}
	return nil
}

func (l *list) Views() []string    { return slices.Clone(engineapi.Views) }
func (l *list) Required() []string { return nil }
func (l *list) Fields() []string   { return []string{l.field} }

func (l *list) Fill(body map[string]any, images map[string]string) {
	var out []string
	for _, v := range engineapi.Views {
		if uri := images[v]; uri != "" {
			out = append(out, uri)
		}
	}
	body[l.field] = out
}

// labeled takes the front in its own field and the side views as a list of objects that each
// name their view: view_images: [{"view": "back", "image_url": "..."}] (Hunyuan 3D v3.6).
type labeled struct {
	front, field string
	// view and url are the item's fields; labels maps Forja's view to the value the endpoint
	// expects for it.
	view, url string
	labels    map[string]string
	required  bool
}

func labeledList(in inputSchema) ViewLayout {
	front := in.frontField()
	if front == "" {
		return nil
	}
	names := make([]string, 0, len(in.props))
	for name := range in.props {
		names = append(names, name)
	}
	slices.Sort(names) // one answer when a schema has two such lists
	for _, name := range names {
		if in.typeOf(name) != "array" {
			continue
		}
		item := resolve(arrayItems(in.props[name]), in.schemas)
		l := labeledItem(item, in.schemas)
		if l == nil {
			continue
		}
		l.front, l.field, l.required = front, name, slices.Contains(in.required, name)
		return l
	}
	return nil
}

// labeledItem recognizes an object with an image URL and a view chosen from a list that names
// at least one of Forja's side views.
func labeledItem(item, schemas map[string]any) *labeled {
	props, _ := item["properties"].(map[string]any)
	l := &labeled{labels: map[string]string{}}
	for name, p := range props {
		if typeOf(p, schemas) != "string" {
			continue
		}
		if enum := stringsOf(resolve(p, schemas)["enum"]); len(enum) > 0 {
			labels := map[string]string{}
			for _, v := range engineapi.Views[1:] {
				for _, e := range enum {
					if strings.EqualFold(e, v) {
						labels[v] = e
					}
				}
			}
			if len(labels) > 0 {
				l.view, l.labels = name, labels
			}
		} else if name == "url" || strings.HasSuffix(name, "image_url") {
			l.url = name
		}
	}
	if l.view == "" || l.url == "" {
		return nil
	}
	return l
}

func (l *labeled) Views() []string {
	out := []string{"front"}
	for _, v := range engineapi.Views[1:] {
		if l.labels[v] != "" {
			out = append(out, v)
		}
	}
	return out
}

func (l *labeled) Required() []string { return nil }
func (l *labeled) Fields() []string   { return []string{l.front, l.field} }

func (l *labeled) Fill(body map[string]any, images map[string]string) {
	body[l.front] = images["front"]
	items := []map[string]string{}
	for _, v := range engineapi.Views[1:] {
		if uri := images[v]; uri != "" && l.labels[v] != "" {
			items = append(items, map[string]string{l.view: l.labels[v], l.url: uri})
		}
	}
	if len(items) > 0 || l.required {
		body[l.field] = items
	}
}

// arrayItems is an array property's item schema, looking through anyOf with null.
func arrayItems(node any) any {
	n, _ := node.(map[string]any)
	if items, ok := n["items"]; ok {
		return items
	}
	for _, branch := range anySlice(n["anyOf"]) {
		if b, ok := branch.(map[string]any); ok && b["items"] != nil {
			return b["items"]
		}
	}
	return nil
}
