// The Caddy binary of bulletproofsoftware-front: Caddy's own command with its
// standard modules, the same program as caddy/cmd/caddy/main.go, built from
// source in images/front/Dockerfile so its Go toolchain and modules can be
// pinned (docs/base-images.md, "Caddy built from source").
package main

import (
	caddycmd "github.com/caddyserver/caddy/v2/cmd"

	_ "github.com/caddyserver/caddy/v2/modules/standard"
)

func main() {
	caddycmd.Main()
}
