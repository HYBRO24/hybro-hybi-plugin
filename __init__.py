"""hybro-crm: Хайбі оформлює замовлення в KeyCRM. Опис — README.md."""
from .order import SCHEMA, create_order
from .sync import on_turn


def register(ctx):
    ctx.register_tool(
        name="create_order",
        toolset="hybro_crm",
        schema=SCHEMA,
        handler=create_order,
        description="Оформлення замовлення HYBRO в KeyCRM",
        emoji="🧾",
    )
    # after every reply: copy the order's chat to KeyCRM and keep appending to it
    if hasattr(ctx, "register_hook"):
        ctx.register_hook("post_llm_call", on_turn)
