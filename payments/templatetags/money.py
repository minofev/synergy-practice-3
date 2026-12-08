from decimal import Decimal

from django import template

register = template.Library()


@register.filter
def rub(value):
    """12345.5 -> «12 345,50 ₽» с неразрывными пробелами."""
    if value in (None, ""):
        return ""
    text = f"{Decimal(value):,.2f}".replace(",", "\u00a0").replace(".", ",")
    return f"{text}\u00a0₽"
