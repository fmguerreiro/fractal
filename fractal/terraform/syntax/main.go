package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"

	"github.com/hashicorp/hcl/v2"
	"github.com/hashicorp/hcl/v2/hclparse"
	"github.com/hashicorp/hcl/v2/hclsyntax"
	"github.com/zclconf/go-cty/cty"
)

type call struct {
	Label  string `json:"label"`
	Source string `json:"source"`
	Start  int    `json:"start"`
	End    int    `json:"end"`
	Line   int    `json:"line"`
}

type asset struct {
	Path     string `json:"path"`
	Line     int    `json:"line"`
	Read     bool   `json:"read"`
	Template bool   `json:"template,omitempty"`
}

type issue struct {
	Line   int    `json:"line"`
	Reason string `json:"reason"`
}
type evidenceRef struct {
	Parts []string `json:"parts"`
	Line  int      `json:"line"`
}

type evidenceAttr struct {
	Name        string        `json:"name"`
	Hash        string        `json:"hash"`
	Refs        []evidenceRef `json:"refs,omitempty"`
	Static      *string       `json:"static,omitempty"`
	Unsupported bool          `json:"unsupported,omitempty"`
}

type evidenceBlock struct {
	Type   string         `json:"type"`
	Labels []string       `json:"labels"`
	Line   int            `json:"line"`
	Attrs  []evidenceAttr `json:"attrs,omitempty"`
}

func attributeEvidence(attr *hclsyntax.Attribute, prefix string, data []byte, iterators []string) evidenceAttr {
	path := prefix + attr.Name
	span := attr.Expr.Range()
	hash := fmt.Sprintf("%x", sha256.Sum256(data[span.Start.Byte:span.End.Byte]))
	item := evidenceAttr{Name: path, Hash: hash}
	if path == "lifecycle.ignore_changes" {
		// These traversals name fields on the current resource.
		return item
	}
	if path == "alias" {
		if template, ok := attr.Expr.(*hclsyntax.TemplateExpr); ok && len(template.Parts) == 1 {
			if literal, ok := template.Parts[0].(*hclsyntax.LiteralValueExpr); ok && literal.Val.Type() == cty.String && literal.Val.IsKnown() && !literal.Val.IsNull() {
				value := literal.Val.AsString()
				item.Static = &value
			}
		}
	}
	if path == "provider" {
		traversal, ok := attr.Expr.(*hclsyntax.ScopeTraversalExpr)
		item.Unsupported = !ok || len(traversal.Traversal) < 1 || len(traversal.Traversal) > 2
		if ok && len(traversal.Traversal) == 2 {
			_, attribute := traversal.Traversal[1].(hcl.TraverseAttr)
			item.Unsupported = item.Unsupported || !attribute
		}
	}
	for _, traversal := range attr.Expr.Variables() {
		if slices.Contains(iterators, traversal.RootName()) {
			continue
		}
		ref := evidenceRef{Line: traversal.SourceRange().Start.Line}
		for _, part := range traversal {
			switch step := part.(type) {
			case hcl.TraverseRoot:
				ref.Parts = append(ref.Parts, step.Name)
			case hcl.TraverseAttr:
				ref.Parts = append(ref.Parts, step.Name)
			case hcl.TraverseIndex:
				ref.Parts = append(ref.Parts, "[]")
			}
		}
		item.Refs = append(item.Refs, ref)
	}
	return item
}

func (doc *document) evidenceBody(body *hclsyntax.Body, prefix string, data []byte, iterators []string, attrs *[]evidenceAttr) {
	names := make([]string, 0, len(body.Attributes))
	for name := range body.Attributes {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		*attrs = append(*attrs, attributeEvidence(body.Attributes[name], prefix, data, iterators))
	}
	for _, block := range body.Blocks {
		span := block.Range()
		hash := fmt.Sprintf("%x", sha256.Sum256(data[span.Start.Byte:span.End.Byte]))
		*attrs = append(*attrs, evidenceAttr{Name: "@block." + prefix + block.Type, Hash: hash})
		if block.Type == "dynamic" {
			doc.dynamicEvidence(block, prefix, data, iterators, attrs)
			continue
		}
		doc.evidenceBody(block.Body, prefix+block.Type+".", data, iterators, attrs)
	}
}

func (doc *document) dynamicEvidence(block *hclsyntax.Block, prefix string, data []byte, iterators []string, attrs *[]evidenceAttr) {
	if len(block.Labels) != 1 {
		doc.Issues = append(doc.Issues, issue{block.DefRange().Start.Line, "dynamic block needs exactly one label"})
		return
	}
	iterator := block.Labels[0]
	if attr := block.Body.Attributes["iterator"]; attr != nil {
		iterator = hcl.ExprAsKeyword(attr.Expr)
		if iterator == "" {
			doc.Issues = append(doc.Issues, issue{attr.SrcRange.Start.Line, "dynamic block iterator is not a plain name"})
			return
		}
	}
	prefix += "dynamic." + block.Labels[0] + "."
	// for_each is evaluated outside the scope of the iterator it feeds.
	if attr := block.Body.Attributes["for_each"]; attr != nil {
		*attrs = append(*attrs, attributeEvidence(attr, prefix, data, iterators))
	}
	inner := append(slices.Clone(iterators), iterator)
	if attr := block.Body.Attributes["labels"]; attr != nil {
		*attrs = append(*attrs, attributeEvidence(attr, prefix, data, inner))
	}
	for _, content := range block.Body.Blocks {
		doc.evidenceBody(content.Body, prefix+content.Type+".", data, inner, attrs)
	}
}

func (doc *document) collectEvidence(body *hclsyntax.Body, data []byte) {
	for _, block := range body.Blocks {
		item := evidenceBlock{Type: block.Type, Labels: block.Labels, Line: block.DefRange().Start.Line}
		doc.evidenceBody(block.Body, "", data, nil, &item.Attrs)
		doc.Blocks = append(doc.Blocks, item)
	}
}

type document struct {
	Path   string          `json:"path"`
	Hash   string          `json:"hash"`
	Test   bool            `json:"test"`
	Root   bool            `json:"root,omitempty"`
	Calls  []call          `json:"calls,omitempty"`
	Assets []asset         `json:"assets,omitempty"`
	Issues []issue         `json:"issues,omitempty"`
	Blocks []evidenceBlock `json:"blocks,omitempty"`
}

func (doc *document) scanCalls(body hcl.Body, label string, isJSON bool) {
	var labels []string
	if !doc.Test {
		labels = []string{"name"}
	}
	content, _, diags := body.PartialContent(&hcl.BodySchema{Blocks: []hcl.BlockHeaderSchema{{Type: "module", LabelNames: labels}}})
	doc.addDiagnostics(diags)
	for _, block := range content.Blocks {
		attrs, _, diags := block.Body.PartialContent(&hcl.BodySchema{Attributes: []hcl.AttributeSchema{{Name: "source", Required: true}}})
		doc.addDiagnostics(diags)
		attr := attrs.Attributes["source"]
		if attr == nil {
			continue
		}
		span := attr.Expr.Range()
		value, diags := attr.Expr.Value(nil)
		native, plain := attr.Expr.(*hclsyntax.TemplateExpr)
		if diags.HasErrors() || value.IsNull() || value.Type() != cty.String || (!isJSON && (!plain || !native.IsStringLiteral())) {
			doc.Issues = append(doc.Issues, issue{span.Start.Line, "module source is not a literal string"})
			continue
		}
		name := label
		if !doc.Test {
			name = block.Labels[0]
		}
		doc.Calls = append(doc.Calls, call{name, value.AsString(), span.Start.Byte, span.End.Byte, span.Start.Line})
	}
}

func (doc *document) addDiagnostics(diags hcl.Diagnostics) {
	for _, diag := range diags {
		if diag.Severity == hcl.DiagError {
			line := 1
			if diag.Subject != nil {
				line = diag.Subject.Start.Line
			}
			doc.Issues = append(doc.Issues, issue{line, diag.Summary})
		}
	}
}

func modulePath(expr hclsyntax.Expression) (*hclsyntax.ScopeTraversalExpr, string, bool) {
	tpl, ok := expr.(*hclsyntax.TemplateExpr)
	if !ok || len(tpl.Parts) != 2 {
		return nil, "", false
	}
	ref, ok := tpl.Parts[0].(*hclsyntax.ScopeTraversalExpr)
	if !ok || ref.Traversal.RootName() != "path" || len(ref.Traversal) != 2 {
		return nil, "", false
	}
	attr, ok := ref.Traversal[1].(hcl.TraverseAttr)
	if !ok || attr.Name != "module" {
		return nil, "", false
	}
	literal, ok := tpl.Parts[1].(*hclsyntax.LiteralValueExpr)
	if !ok || literal.Val.Type() != cty.String {
		return nil, "", false
	}
	suffix := literal.Val.AsString()
	return ref, strings.TrimPrefix(suffix, "/"), strings.HasPrefix(suffix, "/") && !strings.ContainsAny(suffix, "\r\n")
}

func (doc *document) scanNative(body *hclsyntax.Body) {
	seen := make(map[*hclsyntax.ScopeTraversalExpr]bool)
	hclsyntax.VisitAll(body, func(node hclsyntax.Node) hcl.Diagnostics {
		line := node.Range().Start.Line
		switch expr := node.(type) {
		case *hclsyntax.FunctionCallExpr:
			switch expr.Name {
			case "file", "filebase64", "fileexists", "filemd5", "filesha1", "filesha256", "filesha512", "filebase64sha256", "filebase64sha512", "templatefile":
				if !doc.Test && len(expr.Args) > 0 {
					if ref, path, ok := modulePath(expr.Args[0]); ok {
						seen[ref] = true
						doc.Assets = append(doc.Assets, asset{path, line, true, expr.Name == "templatefile"})
						break
					}
				}
				doc.Issues = append(doc.Issues, issue{line, "unverified path in " + expr.Name + "()"})
			case "fileset", "abspath", "pathexpand":
				doc.Issues = append(doc.Issues, issue{line, "unverified path in " + expr.Name + "()"})
			}
		case *hclsyntax.TemplateExpr:
			if !doc.Test {
				if ref, path, ok := modulePath(expr); ok && !seen[ref] {
					seen[ref] = true
					doc.Assets = append(doc.Assets, asset{path, line, false, false})
				}
			}
		case *hclsyntax.ScopeTraversalExpr:
			if expr.Traversal.RootName() == "path" && !seen[expr] {
				name := "path"
				if len(expr.Traversal) > 1 {
					if attr, ok := expr.Traversal[1].(hcl.TraverseAttr); ok {
						name += "." + attr.Name
					}
				}
				doc.Issues = append(doc.Issues, issue{line, "unverified use of " + name})
			}
		case *hclsyntax.Block:
			if expr.Type == "provisioner" || (expr.Type == "data" && len(expr.Labels) > 0 && expr.Labels[0] == "external") {
				doc.Issues = append(doc.Issues, issue{line, "unverified script paths"})
			}
			if expr.Type == "mock_provider" && expr.Body.Attributes["source"] != nil {
				doc.Issues = append(doc.Issues, issue{line, "external mock provider data path"})
			}
		}
		return nil
	})
	// VisitAll walks each body's attributes in random map order.
	slices.SortStableFunc(doc.Issues, func(a, b issue) int { return a.Line - b.Line })
	slices.SortStableFunc(doc.Assets, func(a, b asset) int { return a.Line - b.Line })
}

func opaqueJSON(value any) bool {
	switch v := value.(type) {
	case string:
		return strings.Contains(v, "${") || strings.Contains(v, "%{")
	case map[string]any:
		for key, child := range v {
			if key == "provisioner" || key == "external" || key == "mock_provider" || opaqueJSON(child) {
				return true
			}
		}
	case []any:
		for _, child := range v {
			if opaqueJSON(child) {
				return true
			}
		}
	}
	return false
}

func scan(root, path string, evidence bool) (document, error) {
	doc := document{Path: path, Test: strings.HasSuffix(path, ".tftest.hcl") || strings.HasSuffix(path, ".tftest.json")}
	data, err := os.ReadFile(filepath.Join(root, path))
	if err != nil {
		return doc, err
	}
	doc.Hash = fmt.Sprintf("%x", sha256.Sum256(data))
	isJSON := strings.HasSuffix(path, ".json")
	parser := hclparse.NewParser()
	var file *hcl.File
	var diags hcl.Diagnostics
	if isJSON {
		file, diags = parser.ParseJSON(data, path)
	} else {
		file, diags = parser.ParseHCL(data, path)
	}
	doc.addDiagnostics(diags)
	if diags.HasErrors() {
		return doc, nil
	}
	if doc.Test {
		content, _, diags := file.Body.PartialContent(&hcl.BodySchema{Blocks: []hcl.BlockHeaderSchema{{Type: "run", LabelNames: []string{"name"}}}})
		doc.addDiagnostics(diags)
		for _, run := range content.Blocks {
			doc.scanCalls(run.Body, run.Labels[0], isJSON)
		}
	} else {
		doc.scanCalls(file.Body, "", isJSON)
		content, _, diags := file.Body.PartialContent(&hcl.BodySchema{Blocks: []hcl.BlockHeaderSchema{{Type: "terraform"}}})
		doc.addDiagnostics(diags)
		for _, block := range content.Blocks {
			header := &hcl.BodySchema{Blocks: []hcl.BlockHeaderSchema{{Type: "backend", LabelNames: []string{"type"}}, {Type: "cloud"}}}
			root, _, diags := block.Body.PartialContent(header)
			doc.addDiagnostics(diags)
			doc.Root = doc.Root || len(root.Blocks) > 0
		}
	}
	name := filepath.Base(path)
	name = strings.TrimSuffix(strings.TrimSuffix(name, ".json"), ".tf")
	if len(doc.Calls) > 0 && (name == "override" || strings.HasSuffix(name, "_override")) {
		doc.Issues = append(doc.Issues, issue{1, "module source in a Terraform override file"})
	}
	for _, call := range doc.Calls {
		if call.Start >= call.End || call.End > len(data) || data[call.Start] != '"' || data[call.End-1] != '"' {
			doc.Issues = append(doc.Issues, issue{call.Line, "module source is not a quoted string"})
		}
	}
	if body, ok := file.Body.(*hclsyntax.Body); ok {
		if evidence && !doc.Test {
			doc.collectEvidence(body, data)
		}
		doc.scanNative(body)
	} else {
		var value any
		if json.Unmarshal(data, &value) != nil || opaqueJSON(value) {
			doc.Issues = append(doc.Issues, issue{1, "unverified Terraform JSON expression or script path"})
		}
	}
	return doc, nil
}

func run() error {
	var request struct {
		Root     string
		Paths    []string
		Evidence bool
	}
	if err := json.NewDecoder(os.Stdin).Decode(&request); err != nil {
		return err
	}
	docs := make([]document, 0, len(request.Paths))
	for _, path := range request.Paths {
		doc, err := scan(request.Root, path, request.Evidence)
		if err != nil {
			return err
		}
		docs = append(docs, doc)
	}
	return json.NewEncoder(os.Stdout).Encode(docs)
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
