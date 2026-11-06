// Package mcp is what a coding agent sees of fleet: the stdio MCP server, the
// PreToolUse hook, and the Claude Code configuration that wires both in.
// The server is a thin proxy to fleetd's socket; it holds no state a restart
// would miss except the session's digest cursor.
//
// The protocol is hand-written on the standard library: JSON-RPC 2.0, one
// message per line, and only the methods Claude Code uses (build contract).
package mcp

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"slices"
	"sync"
)

// Versions this server speaks, newest first. Claude Code 2.1.319 asks for
// 2025-11-25; structuredContent needs 2025-06-18 or later.
var protocolVersions = []string{"2025-11-25", "2025-06-18"}

// JSON-RPC error codes.
const (
	codeParse          = -32700
	codeInvalidRequest = -32600
	codeNoMethod       = -32601
	codeInvalidParams  = -32602
)

type request struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"` // a string or a number; 0 is a real id, so absence is nil here
	Method  string          `json:"method"`
	Params  json.RawMessage `json:"params"`
}

type response struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"`
	Result  any             `json:"result,omitempty"`
	Error   *rpcError       `json:"error,omitempty"`
}

type rpcError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

// Serve answers requests from r on w until r ends or ctx does. Each tool call
// runs in its own goroutine, so a land_wait that blocks for minutes does not
// stop this loop from answering a ping or running a parallel tool call.
func (s *Server) Serve(ctx context.Context, r io.Reader, w io.Writer) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	out := &output{w: w}
	calls := &inflight{cancels: map[string]context.CancelFunc{}}
	defer calls.wg.Wait() // after cancel, so blocked waits are recorded as ended before we exit

	lines := make(chan []byte)
	readErr := make(chan error, 1)
	go func() {
		br := bufio.NewReader(r)
		for {
			line, err := br.ReadBytes('\n')
			if len(line) > 0 {
				select {
				case lines <- line:
				case <-ctx.Done():
					return
				}
			}
			if err != nil {
				readErr <- err
				return
			}
		}
	}()
	for {
		select {
		case <-ctx.Done():
			cancel()
			return ctx.Err()
		case err := <-readErr:
			cancel()
			if errors.Is(err, io.EOF) {
				return nil // the client went away: the normal end of a session
			}
			return fmt.Errorf("read stdin: %w", err)
		case line := <-lines:
			if err := s.handle(ctx, line, out, calls); err != nil {
				cancel()
				return err
			}
		}
	}
}

// handle answers one line. Only a failure to write ends the session.
func (s *Server) handle(ctx context.Context, line []byte, out *output, calls *inflight) error {
	if len(trimSpace(line)) == 0 {
		return nil
	}
	var req request
	if err := json.Unmarshal(line, &req); err != nil {
		var batch []json.RawMessage
		if json.Unmarshal(line, &batch) == nil {
			return out.fail(nil, codeInvalidRequest, "batches are not supported")
		}
		return out.fail(nil, codeParse, "not valid JSON")
	}
	if req.JSONRPC != "2.0" || req.Method == "" {
		return out.fail(req.ID, codeInvalidRequest, `want {"jsonrpc":"2.0","method":...}`)
	}
	if req.ID == nil { // a notification: never answered
		if req.Method == "notifications/cancelled" {
			var p struct {
				RequestID json.RawMessage `json:"requestId"`
			}
			if json.Unmarshal(req.Params, &p) == nil {
				calls.cancel(string(p.RequestID))
			}
		}
		return nil
	}
	switch req.Method {
	case "initialize":
		return out.reply(req.ID, initialize(req.Params))
	case "ping":
		return out.reply(req.ID, struct{}{})
	case "tools/list":
		return out.reply(req.ID, map[string]any{"tools": toolDefs})
	case "tools/call":
		var p struct {
			Name      string          `json:"name"`
			Arguments json.RawMessage `json:"arguments"`
		}
		if err := json.Unmarshal(req.Params, &p); err != nil {
			return out.fail(req.ID, codeInvalidParams, "tools/call: "+err.Error())
		}
		tool, ok := s.tools()[p.Name]
		if !ok {
			return out.fail(req.ID, codeInvalidParams, "unknown tool "+p.Name)
		}
		callCtx := calls.start(ctx, string(req.ID))
		go func() {
			defer calls.done(string(req.ID))
			res := runTool(callCtx, tool, p.Arguments)
			if callCtx.Err() != nil {
				return // cancelled: the client has stopped listening for this id
			}
			if err := out.reply(req.ID, res); err != nil {
				s.log.Warn("write tool result", "tool", p.Name, "err", err)
			}
		}()
		return nil
	}
	return out.fail(req.ID, codeNoMethod, "method not found: "+req.Method)
}

// initialize echoes the client's version when we speak it, and otherwise
// offers our newest, as the spec asks.
func initialize(params json.RawMessage) any {
	var p struct {
		ProtocolVersion string `json:"protocolVersion"`
	}
	v := protocolVersions[0]
	if json.Unmarshal(params, &p) == nil && slices.Contains(protocolVersions, p.ProtocolVersion) {
		v = p.ProtocolVersion
	}
	return map[string]any{
		"protocolVersion": v,
		"capabilities":    map[string]any{"tools": map[string]any{}},
		"serverInfo":      map[string]string{"name": "fleet", "version": "0"},
	}
}

// output serialises writes: tool goroutines finish in any order and a line
// must never interleave with another.
type output struct {
	mu sync.Mutex
	w  io.Writer
}

func (o *output) write(r response) error {
	r.JSONRPC = "2.0"
	if r.ID == nil {
		r.ID = json.RawMessage("null")
	}
	b, err := json.Marshal(r)
	if err != nil {
		return fmt.Errorf("encode reply: %w", err)
	}
	o.mu.Lock()
	defer o.mu.Unlock()
	if _, err := o.w.Write(append(b, '\n')); err != nil {
		return fmt.Errorf("write stdout: %w", err)
	}
	return nil
}

func (o *output) reply(id json.RawMessage, result any) error {
	return o.write(response{ID: id, Result: result})
}

func (o *output) fail(id json.RawMessage, code int, msg string) error {
	return o.write(response{ID: id, Error: &rpcError{Code: code, Message: msg}})
}

// inflight tracks running tool calls so notifications/cancelled can stop one
// and Serve can wait for all of them.
type inflight struct {
	wg      sync.WaitGroup
	mu      sync.Mutex
	cancels map[string]context.CancelFunc
}

func (f *inflight) start(ctx context.Context, id string) context.Context {
	ctx, cancel := context.WithCancel(ctx)
	f.mu.Lock()
	defer f.mu.Unlock()
	f.cancels[id] = cancel
	f.wg.Add(1)
	return ctx
}

func (f *inflight) done(id string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if cancel, ok := f.cancels[id]; ok {
		cancel()
		delete(f.cancels, id)
	}
	f.wg.Done()
}

func (f *inflight) cancel(id string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if cancel, ok := f.cancels[id]; ok {
		cancel()
	}
}

func trimSpace(b []byte) []byte {
	for len(b) > 0 && (b[0] == ' ' || b[0] == '\n' || b[0] == '\r' || b[0] == '\t') {
		b = b[1:]
	}
	return b
}
