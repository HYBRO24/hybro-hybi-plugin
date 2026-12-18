"""hybro-crm: Хайбі оформлює замовлення в KeyCRM. Опис — README.md."""
from .order import SCHEMA, create_order


def register(ctx):
    ctx.register_tool(
        name="create_order",
        toolset="hybro_crm",
        schema=SCHEMA,
        handler=create_order,
        description="Оформлення замовлення HYBRO в KeyCRM",
        emoji="🧾",
    )
