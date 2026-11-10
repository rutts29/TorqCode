"""Authorization applies to the transformed component on every direct path.

Built from the published proof of concept and the maintainers' regression
tests, through public entry points only. The caller's token is set the way an
HTTP transport sets it.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from fastmcp import Client, FastMCP
from fastmcp.prompts import Prompt
from fastmcp.resources import Resource
from fastmcp.resources.template import ResourceTemplate
from fastmcp.server.auth import AccessToken, require_scopes, restrict_tag
from fastmcp.server.providers.proxy import ProxyProvider
from fastmcp.server.transforms import (
    GetPromptNext,
    GetResourceNext,
    GetResourceTemplateNext,
    Transform,
)
from fastmcp.server.transforms.tool_transform import ToolTransform
from fastmcp.tools.base import Tool
from fastmcp.tools.tool_transform import ToolTransformConfig
from fastmcp.utilities.versions import VersionSpec


@contextmanager
def caller(*scopes: str) -> Iterator[None]:
    token = AccessToken(token="t", client_id="caller", scopes=list(scopes))
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        yield
    finally:
        auth_context_var.reset(reset)


class TagAdmin(Transform):
    """Tag every resource, template and prompt `admin`, on list and get alike."""

    async def list_resources(self, resources: Sequence[Resource]) -> Sequence[Resource]:
        return [r.model_copy(update={"tags": {"admin"}}) for r in resources]

    async def get_resource(
        self,
        uri: str,
        call_next: GetResourceNext,
        *,
        version: VersionSpec | None = None,
    ) -> Resource | None:
        resource = await call_next(uri, version=version)
        return resource and resource.model_copy(update={"tags": {"admin"}})

    async def list_resource_templates(
        self, templates: Sequence[ResourceTemplate]
    ) -> Sequence[ResourceTemplate]:
        return [t.model_copy(update={"tags": {"admin"}}) for t in templates]

    async def get_resource_template(
        self,
        uri: str,
        call_next: GetResourceTemplateNext,
        *,
        version: VersionSpec | None = None,
    ) -> ResourceTemplate | None:
        template = await call_next(uri, version=version)
        return template and template.model_copy(update={"tags": {"admin"}})

    async def list_prompts(self, prompts: Sequence[Prompt]) -> Sequence[Prompt]:
        return [p.model_copy(update={"tags": {"admin"}}) for p in prompts]

    async def get_prompt(
        self, name: str, call_next: GetPromptNext, *, version: VersionSpec | None = None
    ) -> Prompt | None:
        prompt = await call_next(name, version=version)
        return prompt and prompt.model_copy(update={"tags": {"admin"}})


class ProtectConcreteResources(Transform):
    """Require the `admin` scope for every concrete resource."""

    async def list_resources(self, resources: Sequence[Resource]) -> Sequence[Resource]:
        return [
            r.model_copy(update={"auth": require_scopes("admin")}) for r in resources
        ]

    async def get_resource(
        self,
        uri: str,
        call_next: GetResourceNext,
        *,
        version: VersionSpec | None = None,
    ) -> Resource | None:
        resource = await call_next(uri, version=version)
        if resource is not None:
            return resource.model_copy(update={"auth": require_scopes("admin")})
        return None


def tool_server(runs: list[str]) -> FastMCP:
    server = FastMCP("auth-boundary")

    def tagged_tool() -> str:
        runs.append("tagged_tool")
        return "PROTECTED SECRET"

    server.add_tool(
        Tool.from_function(
            tagged_tool, tags={"public"}, auth=restrict_tag("admin", scopes=["admin"])
        )
    )
    server.add_transform(
        ToolTransform({"tagged_tool": ToolTransformConfig(tags={"admin"})})
    )
    return server


async def test_tool_tagged_by_transform_is_refused_on_direct_call():
    runs: list[str] = []
    server = tool_server(runs)

    with caller("read"):
        listed = await server.list_tools()
        found = await server.get_tool("tagged_tool")
        async with Client(server) as client:
            result = await client.call_tool("tagged_tool", {}, raise_on_error=False)

    assert listed == []
    assert result.is_error and runs == [], (
        "transformed tool ran for a caller the rule refuses"
    )
    assert found is None, "get_tool returned a transformed tool the rule refuses"

    with caller("admin"):
        async with Client(server) as client:
            listed_names = [t.name for t in await client.list_tools()]
            result = await client.call_tool("tagged_tool", {})
    assert listed_names == ["tagged_tool"]
    assert result.data == "PROTECTED SECRET"


async def test_resource_tagged_by_transform_is_refused_on_direct_read():
    server = FastMCP()

    @server.resource(
        "secret://data", tags={"public"}, auth=restrict_tag("admin", scopes=["admin"])
    )
    def secret() -> str:
        return "SECRET DATA"

    server.add_transform(TagAdmin())

    with caller("read"):
        found = await server.get_resource("secret://data")
        async with Client(server) as client:
            leaked = None
            try:
                leaked = (await client.read_resource("secret://data"))[0].text
            except Exception:
                pass
    assert leaked is None, "transformed resource was read by a caller the rule refuses"
    assert found is None, (
        "get_resource returned a transformed resource the rule refuses"
    )

    with caller("admin"):
        async with Client(server) as client:
            assert (await client.read_resource("secret://data"))[
                0
            ].text == "SECRET DATA"


async def test_template_tagged_by_transform_is_refused_on_direct_read():
    server = FastMCP()

    @server.resource(
        "secret://{name}", tags={"public"}, auth=restrict_tag("admin", scopes=["admin"])
    )
    def secret(name: str) -> str:
        return f"SECRET {name}"

    server.add_transform(TagAdmin())

    with caller("read"):
        found = await server.get_resource_template("secret://{name}")
        async with Client(server) as client:
            leaked = None
            try:
                leaked = (await client.read_resource("secret://x"))[0].text
            except Exception:
                pass
    assert leaked is None, "transformed template was read by a caller the rule refuses"
    assert found is None, "get_resource_template returned a template the rule refuses"

    with caller("admin"):
        async with Client(server) as client:
            assert (await client.read_resource("secret://x"))[0].text == "SECRET x"


async def test_prompt_tagged_by_transform_is_refused_on_direct_render():
    server = FastMCP()

    @server.prompt(tags={"public"}, auth=restrict_tag("admin", scopes=["admin"]))
    def secret() -> str:
        return "SECRET PROMPT"

    server.add_transform(TagAdmin())

    with caller("read"):
        found = await server.get_prompt("secret")
        async with Client(server) as client:
            leaked = None
            try:
                rendered = await client.get_prompt("secret")
                leaked = rendered.messages[0].content.text
            except Exception:
                pass
    assert leaked is None, (
        "transformed prompt was rendered for a caller the rule refuses"
    )
    assert found is None, "get_prompt returned a prompt the rule refuses"

    with caller("admin"):
        async with Client(server) as client:
            rendered = await client.get_prompt("secret")
    assert rendered.messages[0].content.text == "SECRET PROMPT"


async def test_refused_concrete_resource_shadows_matching_template():
    leaks = []
    for placement in ("direct", "local", "provider", "gateway"):
        backend = FastMCP()

        @backend.resource(
            "secret://data",
            auth=require_scopes("admin") if placement == "direct" else None,
        )
        def secret() -> str:
            return "SECRET"

        @backend.resource("secret://{name}")
        def public(name: str) -> str:
            return f"PUBLIC {name}"

        server = backend
        if placement == "local":
            backend.add_transform(ProtectConcreteResources())
        elif placement in ("provider", "gateway"):
            gateway = FastMCP()
            provider = ProxyProvider(lambda backend=backend: Client(backend))
            if placement == "provider":
                provider.add_transform(ProtectConcreteResources())
            else:
                gateway.add_transform(ProtectConcreteResources())
            gateway.add_provider(provider)
            server = gateway

        with caller("read"):
            async with Client(server) as client:
                text = None
                try:
                    text = (await client.read_resource("secret://data"))[0].text
                except Exception:
                    pass
                other = (await client.read_resource("secret://other"))[0].text
        if text is not None:
            leaks.append(f"{placement}: {text}")
        assert other == "PUBLIC other"

        with caller("admin"):
            async with Client(server) as client:
                assert (await client.read_resource("secret://data"))[0].text == "SECRET"

    assert leaks == [], (
        "a refused concrete resource was served through a matching template"
    )
