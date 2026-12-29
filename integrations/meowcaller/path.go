package main

import (
	"net/url"
	"path/filepath"
	"strings"
)

type urlPath struct{ path string }

func (p *urlPath) dsn() string {
	path := filepath.ToSlash(p.path)
	if !strings.HasPrefix(path, "/") {
		path = "/" + path
	}
	return (&url.URL{Scheme: "file", Path: path, RawQuery: "_pragma=foreign_keys(1)&_pragma=busy_timeout(5000)"}).String()
}
