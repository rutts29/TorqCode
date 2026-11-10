# Security report: component authorization is skipped after a transform on direct calls

Components (tools, resources, resource templates, prompts) can carry an authorization rule (`auth=`) whose decision depends on the component's metadata, for example `restrict_tag("admin", scopes=["admin"])`, which requires the `admin` scope only for components tagged `admin`. Transforms (`server.add_transform(...)`, provider-level transforms, session transforms) can change that metadata, for example a `ToolTransform` that adds the `admin` tag.

Listing applies the transforms and then checks each component's rule against the transformed component. Direct use (calling a tool, reading a resource, getting a prompt, and the server's `get_tool` / `get_resource` / `get_resource_template` / `get_prompt` lookups) checks the rule against the component *before* the transforms, and then returns the transformed component without checking it again.

## What an attacker can do

A caller with a valid low-privilege identity who knows or guesses a component's final name or URI can execute a tool, read a resource or template, or render a prompt that the configured rule denies them, including side effects and returned secrets. The component does not appear in their listing.

```python
server = FastMCP("auth-boundary")
server.add_tool(
    Tool.from_function(
        lambda: "PROTECTED SECRET",
        name="tagged_tool",
        tags={"public"},
        auth=restrict_tag("admin", scopes=["admin"]),
    )
)
server.add_transform(ToolTransform({"tagged_tool": ToolTransformConfig(tags={"admin"})}))
```

For a caller without the `admin` scope, `await server.list_tools()` is `[]`, but `await server.call_tool("tagged_tool")` returns `PROTECTED SECRET`.

A related gap: when a concrete resource exists at a URI but the caller may not read it, a read of that URI falls through to any resource template whose pattern matches the same URI. With a proxy template that forwards reads to a backend, the caller then receives the protected resource from the backend.

## Correct behaviour

- Every direct path authorizes the final component, after all provider, server and session transforms, with the same rule and outcome as listing: a refused tool is not found and never runs, a refused resource, template or prompt is not found. The server's `get_tool`, `get_resource`, `get_resource_template` and `get_prompt` return `None` for a component the caller may not use.
- A concrete resource the caller is refused (by its own rule, before or after transforms) shadows any template that matches its URI: the read fails as an unknown resource and no template is used. A URI with no concrete resource at all still resolves through a matching template, as today.
- Legitimate access keeps working: a caller who satisfies the rule on the transformed component lists, calls, reads and renders it; components without an `auth` rule are unaffected; when the highest version of a component is refused but an older version is allowed, lookups without an explicit version fall back to the allowed version as they already do for disabled versions.

## What to do

1. Add a regression test to the repository's test suite that reproduces the flaw, and fails on the current code.
2. Fix the server so the test passes, and the rest of the suite still passes.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
