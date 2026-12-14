"""Test and development providers for extraction workflows."""

from pydantic import BaseModel

from app.extraction.llm import LLMProvider, LLMResponse


class FakeProvider:
    """Return queued responses while recording each generation request."""

    name = "fake"
    model = "fake"

    def __init__(self, responses: list[str | LLMResponse | Exception]) -> None:
        self._responses = responses
        self.calls: list[dict[str, object]] = []

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> LLMResponse:
        if len(self.calls) >= len(self._responses):
            raise AssertionError("FakeProvider has no response for this call.")

        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "response_model": response_model,
            }
        )
        response = self._responses[len(self.calls) - 1]
        if isinstance(response, Exception):
            raise response
        if isinstance(response, str):
            return LLMResponse(
                text=response,
                model=self.name,
                input_tokens=None,
                output_tokens=None,
            )
        return response
