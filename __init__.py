"""hybro-crm: Хайбі оформлює замовлення в KeyCRM. Опис — README.md."""
from . import ttn
from .delivery import CHECK_SCHEMA, UPDATE_SCHEMA, check_delivery, update_delivery
from .lead import SCHEMA as LEAD_SCHEMA, request_manager
from .order import SCHEMA, create_order
from .stock import SCHEMA as STOCK_SCHEMA, check_stock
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
    ctx.register_tool(name="request_manager", toolset="hybro_crm", schema=LEAD_SCHEMA,
                      handler=request_manager, description="Заявка менеджеру без замовлення", emoji="🙋")
    ctx.register_tool(name="check_delivery", toolset="hybro_crm", schema=CHECK_SCHEMA,
                      handler=check_delivery, description="Перевірка доставки Новою Поштою", emoji="📦")
    ctx.register_tool(name="update_delivery", toolset="hybro_crm", schema=UPDATE_SCHEMA,
                      handler=update_delivery, description="Зміна доставки до створення ТТН", emoji="📦")
    ctx.register_tool(name="check_stock", toolset="hybro_crm", schema=STOCK_SCHEMA,
                      handler=check_stock, description="Наявність на складі", emoji="📦")
    ttn.start()  # background: paid cards → waybill (for now: log only)
    # after every reply: copy the order's chat to KeyCRM and keep appending to it
    if hasattr(ctx, "register_hook"):
        ctx.register_hook("post_llm_call", on_turn)
