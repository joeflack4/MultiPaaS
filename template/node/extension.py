"""This app's own rules on its node. Each is asked before a tool is used, and can only make things stricter."""
from multipaas import Refused
from multipaas.engine import ASK


def no_large_refunds(tool, arguments, context):
    """Return nothing to let it pass, return ASK to have a person decide, or raise Refused. The model reads the reason."""
    if tool == "refund_order" and arguments["amount"] > 500:
        raise Refused("Refunds over $500 are made by hand")
    if tool == "find_order" and context.org == "a-company-with-its-own-agreement":
        return ASK


EXTENSION = {"rules": [no_large_refunds]}
