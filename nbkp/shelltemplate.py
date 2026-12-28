"""
Rendering the shell scripts that nbkp generates, from the templates of a package.

A template is the script as it is read, with ``${{ value }}``, ``<% if … %>`` and
``<# comment #>``, which shell has no use for. See docs/guidelines/generated-script.md.
"""

import shlex
import textwrap
from functools import cache

lazy from jinja2 import Environment, PackageLoader, StrictUndefined


def render(package: str, template: str, /, **values: object) -> str:
    """
    Return *template*, of the ``templates`` folder of *package*, with *values* in it.

    A value that is missing is an error. Nothing is quoted unless the template says so,
    with the ``quote`` filter.
    """
    return _environment(package).get_template(template).render(values)


@cache
def _environment(package: str) -> Environment:
    env = Environment(  # noqa: S701 -- shell scripts, not HTML
        loader=PackageLoader(package),
        undefined=StrictUndefined,
        variable_start_string="${{",
        variable_end_string="}}",
        block_start_string="<%",
        block_end_string="%>",
        comment_start_string="<#",
        comment_end_string="#>",
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["quote"] = shlex.quote
    env.filters["comment_out"] = comment_out
    return env


def comment_out(text: str) -> str:
    """Prefix every non-blank line with ``# ``."""
    return textwrap.indent(text, "# ")
