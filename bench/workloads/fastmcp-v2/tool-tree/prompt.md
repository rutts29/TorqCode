# Browse a server's tools as a tree

A server with many tools fills the model's context with tool definitions it mostly does not need. The search transforms (`fastmcp.server.transforms.search`) hide the catalog behind a search tool, but a model has to guess a query before it knows what the server offers. Many catalogs have a real structure (communication → email, chat; scheduling → calendars, meetings) that a flat list or a search box throws away. Add a transform that lets the server author describe that structure, shows the model only the top-level branches, and reveals a branch's sub-branches and tool definitions as the model browses into it.

```python
from fastmcp.server.transforms.tool_tree import ToolGroup, ToolTree

mcp.add_transform(ToolTree([
    ToolGroup("communication", "Sending and reading messages", children=[
        ToolGroup("email", "Email inboxes", tools=["send_email", "read_inbox"]),
        ToolGroup("chat", "Team chat", tags={"chat"}),
    ]),
    ToolGroup("scheduling", "Calendars and meetings", tools=["book_meeting"]),
]))
# tools/list now shows browse_tools and call_tool
```

## Interface the acceptance tests rely on

Module `fastmcp.server.transforms.tool_tree`:

```python
@dataclass
class ToolGroup:
    name: str
    description: str
    children: Sequence[ToolGroup] = ()
    tools: Sequence[str] = ()          # member tool names
    tags: set[str] | None = None       # a tool with any of these tags is a member too

class ToolTree(CatalogTransform):      # fastmcp.server.transforms.catalog.CatalogTransform
    def __init__(
        self,
        groups: Sequence[ToolGroup],
        *,
        always_visible: list[str] | None = None,
        browse_tool_name: str = "browse_tools",
        call_tool_name: str = "call_tool",
    ) -> None: ...
```

### Construction

`ValueError` if a group name is empty or contains `/`, if two groups under the same parent (or two top-level groups) share a name, or if `browse_tool_name` equals `call_tool_name`.

### Listing

`tools/list` returns the tools named in `always_visible` that exist, then the browse tool, then the call tool. Every other tool is hidden from the listing but stays callable by its own name, as with the search transforms.

### The browse tool

It takes one argument, `path: str = ""`: group names joined with `/`, such as `"communication/email"`. Leading and trailing `/` are ignored, and `""` is the root.

It returns this object as its structured result:

```json
{
  "path": "communication",
  "description": "Sending and reading messages",
  "groups": [
    {"name": "email", "path": "communication/email", "description": "Email inboxes", "tool_count": 2},
    {"name": "chat", "path": "communication/chat", "description": "Team chat", "tool_count": 1}
  ],
  "tools": []
}
```

- `path` is the normalized path; `description` is the group's, or `null` at the root.
- `groups` are the group's direct children, in declaration order. At the root they are the top-level groups.
- `tools` are the tools that are direct members of this group, in catalog order, each in the format `fastmcp.server.transforms.search.base.serialize_tools_for_output_json` produces (the same dicts as `tools/list` entries). At the root, `tools` holds the tools that belong to no group.
- `tool_count` is the number of distinct tools in that child's whole subtree.
- The catalog is the server's real one at the transform's position, after authorization and visibility, with the `always_visible` tools left out. So a tool the caller may not see is never shown, and is not counted.
- A group whose subtree holds no such tool is left out of `groups`, at any depth.
- A tool can belong to several groups (by name or by tag); it is shown in each.
- A path that names no group, or names a group that was left out because it is empty, is an error: the call fails with a tool error whose message contains the path as given.

### The call tool

It takes `name: str` and `arguments: dict | None = None` and calls that tool through the server, like the search transforms' call tool. It only reaches tools that browsing can show: calling an `always_visible` tool, the browse or call tool itself, or a tool outside the catalog through it fails with a tool error.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
