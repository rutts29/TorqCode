# Input fields that go into the system message

Every input field of a signature is rendered in the user message of each request, and described as data in the system message ("Your input fields are: ..."). Some inputs are not data about this request: they are standing context for the whole task, such as a style guide, an `AGENTS.md`, a persona or a tenant's policy. Users want them in the system prompt, where models treat them as guidance, and where they stay identical from call to call so provider prompt caching can reuse them. Today the only way is to rebuild the signature's instructions by hand for every value. Add system input fields.

```python
class Answer(dspy.Signature):
    """Answer the customer's question."""

    policy: str = dspy.InputField(system=True, desc="The tenant's support policy")
    question: str = dspy.InputField()
    answer: str = dspy.OutputField()

support = dspy.Predict(Answer)
support(policy=load_policy(tenant), question="Can I get a refund?")
```

## What to build

`dspy.InputField` is in `dspy/signatures/field.py` and signatures in `dspy/signatures/signature.py`. The prompt is assembled by `Adapter.format` in `dspy/adapters/base.py`, which the built-in `ChatAdapter`, `JSONAdapter` and `XMLAdapter` share. A system field is still an input field of the signature: `Predict` accepts its value, its default and its type checks like any other input.

## Interface the acceptance tests rely on

### Declaring them

- `dspy.InputField(system=True, ...)` declares a system input field. The flag is stored in the field's `json_schema_extra` under the key `"system"`, like the field's `desc`. `dspy.OutputField(system=True)` raises `ValueError`.
- `Signature.system_fields`: a class property, like `input_fields`, giving the input fields declared with `system=True`, in signature order. Fields declared without the flag are not in it.
- `Signature.with_system_values(**values)`: a classmethod returning a new signature in which each named system field has the given value as its default, so callers can bind standing context once (`dspy.Predict(Answer.with_system_values(policy=text))`) instead of passing it on every call. The original signature is unchanged. A name that is not a system field of the signature raises `ValueError`.

### Rendering, for each of the three built-in adapters

`adapter.format(signature, demos, inputs)` returns a prompt in which:

- The system message is what the adapter renders today for the signature **without** its system fields, followed, when at least one system field has a value in `inputs`, by

  ```
  \n\nContext that applies to every request:
  ```

  and then, for each system field with a value, in signature order, `\n\n<name>:\n<value>`, where `<value>` is the value formatted the way the adapter formats an input value in a user message today (`dspy.adapters.utils.format_field_value`): a string as it is, a list or dict as JSON. A system field with no value in `inputs` is left out of this section.
- System fields appear nowhere else: not in the field descriptions or the field structure of the system message, not in the user message of the request, not in the demos' user messages (a demo's value for a system field is ignored), and not in conversation history messages.
- With no system fields in the signature, the prompt is exactly what it is today.
- A system field whose annotation is `dspy.History`, or a `dspy.Type` subclass such as `dspy.Image` or `dspy.Tool`, cannot be rendered as text: `format` raises `TypeError` naming the field.

### Through `Predict`

Calling a `dspy.Predict` whose signature has system fields sends the prompt above to the LM: the value of each system field is in the request's system instructions and not in its messages. A system field's default value is used when the call omits it, as for any input field.

`Predict.bind_system(**values)` binds values to the predictor: it replaces the predictor's signature with `signature.with_system_values(**values)` and returns the predictor, so `dspy.Predict(Answer).bind_system(policy=text)` works. A call that omits a bound field uses the bound value; a call that passes it uses the passed value. Names that are not system fields raise `ValueError`, as for `with_system_values`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
