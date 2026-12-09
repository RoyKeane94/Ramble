from django import template

from accounts.formats import format_day_ordinal

register = template.Library()


@register.filter(name="crm_day")
def crm_day(value):
    """Format a date like ``4th Dec 26``."""
    return format_day_ordinal(value)
