# Transform resource templates the way tools can be transformed

Tools can be reshaped without touching their code: `Tool.from_tool(...)` and the `ToolTransform` server transform rename a tool, rename or hide its arguments, give a hidden argument a fixed value and rewrite descriptions. Resource templates have nothing like it. A template is the same kind of component, with one extra difficulty: its parameters live inside its URI template, so renaming or hiding a parameter changes the URI the template answers to, and a read of the new URI must be turned back into a read of the original template.

```python
from fastmcp.resources.template_transform import (
    ResourceTemplateTransformConfig,
    TemplateArgTransform,
    TransformedResourceTemplate,
)
from fastmcp.server.transforms.template_transform import ResourceTemplateTransform

@mcp.resource("search://{query}{?limit,lang}")
def search(query: str, limit: int = 10, lang: str = "en") -> str: ...

mcp.add_transform(ResourceTemplateTransform({
    "search://{query}{?limit,lang}": ResourceTemplateTransformConfig(
        name="search_docs",
        arguments={
            "query": TemplateArgTransform(name="q", description="Search terms"),
            "lang": TemplateArgTransform(hide=True, default="de"),
        },
    ),
}))
# clients now see  search://{q}{?limit}
```

## Interface the acceptance tests rely on

### `fastmcp.resources.template_transform`

```python
@dataclass
class TemplateArgTransform:
    name: str | None = None          # new parameter name
    description: str | None = None   # new description in the parameters schema
    default: Any = NotSet            # fastmcp.utilities.types.NotSet means "no default"
    hide: bool = False

class TransformedResourceTemplate(ResourceTemplate):
    parent: ResourceTemplate          # the template it was made from

    @classmethod
    def from_template(
        cls,
        template: ResourceTemplate,
        *,
        uri_template: str | None = None,
        name: str | None = None,
        title: str | None = None,
        description: str | None = None,
        mime_type: str | None = None,
        tags: set[str] | None = None,
        meta: dict[str, Any] | None = None,
        arguments: dict[str, TemplateArgTransform] | None = None,
    ) -> TransformedResourceTemplate: ...

class ResourceTemplateTransformConfig:   # same keyword fields as from_template, all optional
    uri_template: str | None = None
    name: str | None = None
    title: str | None = None
    description: str | None = None
    mime_type: str | None = None
    tags: set[str] | None = None
    meta: dict[str, Any] | None = None
    arguments: dict[str, TemplateArgTransform] = {}

    def apply(self, template: ResourceTemplate) -> TransformedResourceTemplate: ...
```

### `fastmcp.server.transforms.template_transform`

```python
class ResourceTemplateTransform(Transform):
    def __init__(self, transforms: dict[str, ResourceTemplateTransformConfig]) -> None: ...
```

## `from_template` rules

A template's parameters are the names in its URI template: path parameters such as `{city}` and query parameters in `{?a,b}` expressions.

- `arguments` keys must be parameters of the parent template. An unknown key raises `ValueError`.
- `name` renames the parameter. Without an explicit `uri_template`, every `{old}` and every `old` inside a `{?...}` expression is rewritten to the new name. Two parameters ending with the same name raise `ValueError`.
- `hide=True` removes the parameter from what clients see. A hidden parameter needs a `default`, or `ValueError`; every read passes the default to the parent. Without an explicit `uri_template`, a hidden query parameter is removed from its `{?...}` expression, and an expression left empty is removed. Hiding a path parameter without an explicit `uri_template` raises `ValueError`.
- `default` on a visible query parameter is used when a URI leaves that parameter out. A `default` on a visible path parameter raises `ValueError`.
- An explicit `uri_template` must contain exactly the visible parameters, under their new names, or `ValueError`.
- `description` replaces that parameter's description in the template's `parameters` JSON schema.
- The transformed template's `parameters` schema is the parent's with renamed keys, hidden parameters removed, and `required` adjusted to match.
- `name`, `title`, `description`, `mime_type`, `tags` and `meta` replace the parent's when given; otherwise the parent's are kept, as are its version, annotations, icons, authorization checks and path-security policy.
- The parent template is not changed.

## Reading

A URI that matches the transformed template is read through the parent: its parameters are mapped back to the parent's names, hidden parameters and missing query defaults are filled in, and the parent's own read runs with them. This works for any parent, including a template from a mounted server or another transformed template, so a mounted server's template still runs through the mounted server. Query parameter values arrive as they do for the parent, so the parent's type conversion still applies. The resource a client gets back has the URI it asked for.

## `ResourceTemplateTransform`

- Keys are the `uri_template` of the template to transform, as that template appears at the point in the transform chain where the transform sits (for example after a mount's namespace).
- Listing replaces each matching template with its transformed version and leaves the others alone.
- A URI that matches a transformed template is resolved to the transformed template. The original URI form of a transformed template no longer resolves through this transform: reading it fails like any unknown resource.
- Two configs that produce the same `uri_template` raise `ValueError` from the constructor.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
