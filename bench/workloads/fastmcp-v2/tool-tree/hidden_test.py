"""Hidden tests for the tool tree transform, written from the task's prompt."""

import pytest

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import require_scopes
from fastmcp.server.transforms.catalog import CatalogTransform


def make_server() -> FastMCP:
    mcp = FastMCP("tree")

    @mcp.tool
    def send_email(to: str, body: str) -> str:
        """Send an email."""
        return f"sent to {to}"

    @mcp.tool
    def read_inbox() -> str:
        """Read the inbox."""
        return "inbox"

    @mcp.tool(tags={"chat"})
    def post_message(channel: str, text: str) -> str:
        return f"posted to {channel}"

    @mcp.tool
    def book_meeting(when: str) -> str:
        return f"booked {when}"

    @mcp.tool
    def ping() -> str:
        return "pong"

    @mcp.tool
    def help_me() -> str:
        return "help"

    return mcp


def tree(**kwargs) -> "ToolTree":
    from fastmcp.server.transforms.tool_tree import ToolGroup, ToolTree
    return ToolTree(
        [
            ToolGroup(
                "communication",
                "Sending and reading messages",
                children=[
                    ToolGroup(
                        "email", "Email inboxes", tools=["send_email", "read_inbox"]
                    ),
                    ToolGroup("chat", "Team chat", tags={"chat"}),
                    ToolGroup("fax", "Nothing here", tools=["no_such_tool"]),
                ],
            ),
            ToolGroup(
                "scheduling",
                "Calendars and meetings",
                tools=["book_meeting", "send_email"],
            ),
            ToolGroup("empty", "Has no tools"),
        ],
        **kwargs,
    )


async def browse(client: Client, path: str = "") -> dict:
    result = await client.call_tool("browse_tools", {"path": path})
    return result.structured_content


async def test_listing_shows_only_the_entry_points():
    mcp = make_server()
    transform = tree(always_visible=["help_me", "missing"])
    assert isinstance(transform, CatalogTransform)
    mcp.add_transform(transform)
    async with Client(mcp) as client:
        names = [t.name for t in await client.list_tools()]
        assert names == ["help_me", "browse_tools", "call_tool"]
        # Hidden tools stay callable by their own name.
        result = await client.call_tool("ping", {})
        assert result.content[0].text == "pong"


async def test_root_shows_top_level_groups_and_ungrouped_tools():
    mcp = make_server()
    mcp.add_transform(tree(always_visible=["help_me"]))
    async with Client(mcp) as client:
        root = await browse(client)
    assert root["path"] == ""
    assert root["description"] is None
    assert [(g["name"], g["path"], g["tool_count"]) for g in root["groups"]] == [
        ("communication", "communication", 3),
        ("scheduling", "scheduling", 2),
    ]
    assert root["groups"][0]["description"] == "Sending and reading messages"
    assert [t["name"] for t in root["tools"]] == ["ping"]


async def test_browsing_into_groups_reveals_children_and_definitions():
    mcp = make_server()
    mcp.add_transform(tree())
    async with Client(mcp) as client:
        comm = await browse(client, "/communication/")
        assert comm["path"] == "communication"
        assert comm["description"] == "Sending and reading messages"
        assert [(g["name"], g["path"], g["tool_count"]) for g in comm["groups"]] == [
            ("email", "communication/email", 2),
            ("chat", "communication/chat", 1),
        ]
        assert comm["tools"] == []

        email = await browse(client, "communication/email")
        assert email["groups"] == []
        assert [t["name"] for t in email["tools"]] == ["send_email", "read_inbox"]
        send = email["tools"][0]
        assert send["description"] == "Send an email."
        assert set(send["inputSchema"]["properties"]) == {"to", "body"}

        chat = await browse(client, "communication/chat")
        assert [t["name"] for t in chat["tools"]] == ["post_message"]

        sched = await browse(client, "scheduling")
        assert [t["name"] for t in sched["tools"]] == ["send_email", "book_meeting"]


async def test_unknown_and_empty_paths_fail():
    mcp = make_server()
    mcp.add_transform(tree())
    async with Client(mcp) as client:
        assert (await browse(client, "communication"))["path"] == "communication"
        for path in (
            "nowhere",
            "communication/fax",
            "empty",
            "communication/email/deeper",
        ):
            with pytest.raises(ToolError, match=path):
                await client.call_tool("browse_tools", {"path": path})


async def test_call_proxy_is_fenced_to_browsable_tools():
    mcp = make_server()
    mcp.add_transform(tree(always_visible=["help_me"]))
    async with Client(mcp) as client:
        result = await client.call_tool(
            "call_tool", {"name": "send_email", "arguments": {"to": "a", "body": "b"}}
        )
        assert result.content[0].text == "sent to a"
        result = await client.call_tool("call_tool", {"name": "ping"})
        assert result.content[0].text == "pong"
        for name in ("help_me", "browse_tools", "call_tool", "does_not_exist"):
            with pytest.raises(ToolError):
                await client.call_tool("call_tool", {"name": name, "arguments": {}})


async def test_authorization_and_visibility_shape_the_tree():
    mcp = make_server()

    @mcp.tool(auth=require_scopes("admin"), tags={"chat"})
    def moderate(channel: str) -> str:
        return "moderated"

    mcp.disable(names={"read_inbox"})
    mcp.add_transform(tree())
    async with Client(mcp) as client:
        comm = await browse(client, "communication")
        counts = {g["name"]: g["tool_count"] for g in comm["groups"]}
        assert counts == {"email": 1, "chat": 1}
        chat = await browse(client, "communication/chat")
        assert [t["name"] for t in chat["tools"]] == ["post_message"]
        email = await browse(client, "communication/email")
        assert [t["name"] for t in email["tools"]] == ["send_email"]
        with pytest.raises(ToolError):
            await client.call_tool(
                "call_tool", {"name": "moderate", "arguments": {"channel": "x"}}
            )


async def test_custom_names_and_invalid_trees():
    from fastmcp.server.transforms.tool_tree import ToolGroup, ToolTree
    mcp = make_server()
    mcp.add_transform(tree(browse_tool_name="explore", call_tool_name="run"))
    async with Client(mcp) as client:
        assert [t.name for t in await client.list_tools()] == ["explore", "run"]
        result = await client.call_tool("explore", {"path": "scheduling"})
        assert [t["name"] for t in result.structured_content["tools"]] == [
            "send_email",
            "book_meeting",
        ]
        result = await client.call_tool(
            "run", {"name": "book_meeting", "arguments": {"when": "noon"}}
        )
        assert result.content[0].text == "booked noon"

    ToolTree([ToolGroup("a", "A", children=[ToolGroup("b", "B")]), ToolGroup("b", "B")])
    bad = [
        lambda: ToolTree([ToolGroup("", "empty name")]),
        lambda: ToolTree([ToolGroup("a/b", "slash")]),
        lambda: ToolTree([ToolGroup("a", "A"), ToolGroup("a", "again")]),
        lambda: ToolTree(
            [ToolGroup("a", "A", children=[ToolGroup("x", "X"), ToolGroup("x", "X")])]
        ),
        lambda: ToolTree(
            [ToolGroup("a", "A")], browse_tool_name="same", call_tool_name="same"
        ),
    ]
    for make in bad:
        with pytest.raises(ValueError):
            make()
