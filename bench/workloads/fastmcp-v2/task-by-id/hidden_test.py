"""Hidden tests for recovering a tool task by id, written from the task's prompt."""

import asyncio

import pytest

from fastmcp import FastMCP
from fastmcp.client import Client
from fastmcp.exceptions import ToolError
from fastmcp_tasks import TasksExtension, ToolTask, call_tool_task

pytestmark = pytest.mark.timeout(30)


def make_server() -> tuple[FastMCP, list[str]]:
    runs: list[str] = []
    mcp = FastMCP("tasks")
    mcp.add_extension(TasksExtension())

    @mcp.tool(task=True)
    async def multiply(a: int, b: int) -> int:
        runs.append("multiply")
        await asyncio.sleep(0.3)
        return a * b

    @mcp.tool(task=True)
    async def boom() -> str:
        runs.append("boom")
        raise ValueError("background failure")

    @mcp.tool(task=True)
    async def nap() -> str:
        runs.append("nap")
        await asyncio.sleep(20)
        return "rested"

    return mcp, runs


async def submit(mcp: FastMCP, name: str, args: dict) -> str:
    async with Client(mcp, mode="auto") as first:
        task = await call_tool_task(first, name, args)
        assert task.tool_name == name
        assert task.create_result is not None
        return task.task_id


async def test_recovered_handle_with_tool_name_hydrates_the_result():
    from fastmcp_tasks import get_tool_task
    mcp, runs = make_server()
    async with Client(mcp, mode="auto"):  # keeps the server running between clients
        task_id = await submit(mcp, "multiply", {"a": 6, "b": 7})
        async with Client(mcp, mode="auto") as second:
            task = await get_tool_task(second, task_id, tool_name="multiply")
            assert isinstance(task, ToolTask)
            assert task.task_id == task_id
            assert task.tool_name == "multiply"
            assert task.create_result is None
            status = await task.status()
            assert status.task_id == task_id
            final = await task.wait(timeout=10)
            assert final.status == "completed"
            result = await task.result()
            assert result.data == 42
            assert await task.result() is result
            assert (await task).data == 42
    assert runs == ["multiply"]


async def test_recovered_handle_without_tool_name_returns_plain_json():
    from fastmcp_tasks import get_tool_task
    mcp, runs = make_server()
    async with Client(mcp, mode="auto"):
        task_id = await submit(mcp, "multiply", {"a": 2, "b": 5})
        async with Client(mcp, mode="auto") as second:
            task = await get_tool_task(second, task_id)
            assert task.tool_name is None
            result = await task.result()
            assert result.data == {"result": 10}
            assert result.structured_content == {"result": 10}
            assert result.is_error is False
            assert result.content[0].text == "10"
    assert runs == ["multiply"]


async def test_unknown_task_id_raises_tool_error():
    from fastmcp_tasks import get_tool_task
    mcp, _ = make_server()
    async with Client(mcp, mode="auto") as client:
        task_id = (await call_tool_task(client, "multiply", {"a": 1, "b": 1})).task_id
        assert (await get_tool_task(client, task_id)).task_id == task_id
        with pytest.raises(ToolError, match="no-such-task-id"):
            await get_tool_task(client, "no-such-task-id")


async def test_failed_task_through_a_recovered_handle():
    from fastmcp_tasks import get_tool_task
    mcp, _ = make_server()
    async with Client(mcp, mode="auto"):
        task_id = await submit(mcp, "boom", {})
        async with Client(mcp, mode="auto") as second:
            task = await get_tool_task(second, task_id, tool_name="boom")
            with pytest.raises(ToolError):
                await task.result()
            quiet = await get_tool_task(
                second, task_id, tool_name="boom", raise_on_error=False
            )
            result = await quiet.result()
            assert result.is_error is True


async def test_cancel_through_a_recovered_handle():
    from fastmcp_tasks import get_tool_task
    mcp, runs = make_server()
    async with Client(mcp, mode="auto"):
        task_id = await submit(mcp, "nap", {})
        async with Client(mcp, mode="auto") as second:
            task = await get_tool_task(second, task_id, tool_name="nap")
            await task.cancel()
            final = await task.wait(timeout=10)
            assert final.status == "cancelled"
            with pytest.raises(ToolError):
                await task.result()
    assert runs == ["nap"]
