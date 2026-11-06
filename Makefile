# One command set, run the same way locally and in CI.
GO          ?= go
STATICCHECK := honnef.co/go/tools/cmd/staticcheck@v0.8.2
ERRCHECK    := github.com/kisielk/errcheck@v1.30.0
EXHAUSTIVE  := github.com/nishanths/exhaustive/cmd/exhaustive@v0.17.1

.PHONY: build test lint check deps
build:
	$(GO) build -o bin/ ./cmd/...

test:
	$(GO) test -race -count=1 ./...

lint:
	test -z "$$(gofmt -l cmd internal)"
	$(GO) vet ./...
	$(GO) run $(STATICCHECK) ./...
	$(GO) run $(ERRCHECK) ./...
	$(GO) run $(EXHAUSTIVE) ./...

# Third-party module count: part of the product story, printed in CI.
deps:
	@$(GO) list -m all | tail -n +2 | wc -l

check: lint test build deps
