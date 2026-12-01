from django import template

from blog.utils import add_ref_param

register = template.Library()


@register.filter(name="outbound_url")
def outbound_url(url: str) -> str:
    """Append site referral attribution (?ref=rohansweblog.com) to external URLs."""
    return add_ref_param(url)
