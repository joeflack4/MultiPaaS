"""CarePath's scripted stand-in, as a Pydantic AI model, so that the loop can be tested without a network or cost."""
import json

from pydantic_ai.messages import ModelRequest, ModelResponse, RetryPromptPart, SystemPromptPart, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from features.agents.model import ScriptedModel


def _json(content) -> str:
    """Pydantic AI hands over plain words for a refusal, and CarePath's script reads JSON."""
    if isinstance(content, str) and not content.startswith("{"):
        return json.dumps({"error": content})
    return content if isinstance(content, str) else json.dumps(content)


async def _answer(messages, info):
    plain = []
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, SystemPromptPart):
                    plain.append({"role": "system", "content": part.content})
                elif isinstance(part, UserPromptPart):
                    plain.append({"role": "user", "content": part.content})
                elif isinstance(part, ToolReturnPart):
                    content = _json(part.content)
                    plain.append({"role": "tool", "tool_call_id": part.tool_call_id, "content": content})
                elif isinstance(part, RetryPromptPart):
                    plain.append({"role": "tool", "tool_call_id": part.tool_call_id, "content": json.dumps({"error": str(part.content)})})
        else:
            calls = [{"id": p.tool_call_id, "function": {"name": p.tool_name, "arguments": p.args}} for p in message.parts
                     if isinstance(p, ToolCallPart)]
            plain.append({"role": "assistant", "content": "", "tool_calls": calls})
    offered = [{"function": {"name": t.name}} for t in (*info.function_tools, *info.output_tools)]
    reply = await ScriptedModel().reply(plain, offered)
    return ModelResponse(parts=[TextPart(reply.text), *(ToolCallPart(c.name, c.arguments, c.id) for c in reply.calls)])


def scripted() -> FunctionModel:
    return FunctionModel(_answer, model_name="scripted")
