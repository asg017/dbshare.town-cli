"""Interactive prompts, following `gh release create`:

- Prompt only when we can: stdin and stdout are terminals and
  DBSHARE_PROMPT_DISABLED is unset (gh: GH_PROMPT_DISABLED, or `prompt disabled`
  in its config).
- Prompt only when the metadata wasn't given: gh asks for title and notes unless
  a notes flag was passed; we ask for every field unless any metadata flag was passed.
- End with a "Submit?" choice, so nothing is published without saying so.
"""

from __future__ import annotations

import os
import sys
import typing as t

from . import records

LICENSES = ['CC0-1.0', 'CC-BY-4.0', 'CC-BY-SA-4.0', 'ODbL-1.0', 'PDDL-1.0']
OTHER = 'Other (type an SPDX identifier)'
NONE = 'None'


def can_prompt() -> bool:
    if 'DBSHARE_PROMPT_DISABLED' in os.environ:
        return False
    return sys.stdin.isatty() and sys.stdout.isatty()


def _validator(key: str) -> t.Callable[[str], bool | str]:
    def check(value: str) -> bool | str:
        try:
            records.validate({key: value})
        except ValueError as e:
            return str(e)
        return True

    return check


def ask_metadata(default_name: str, summary: str) -> dict[str, t.Any] | None:
    """Ask for the record's fields. None when the user picks Cancel.
    Ctrl-C raises KeyboardInterrupt."""
    import questionary

    print(summary, file=sys.stderr)
    name = questionary.text('Name', default=default_name, validate=_validator('name')).unsafe_ask()
    description = questionary.text(
        'Description (optional)',
        instruction="What's in it, and where the data comes from:",
        validate=_validator('description'),
    ).unsafe_ask()
    license_ = questionary.select('License', choices=[NONE, *LICENSES, OTHER], default=NONE).unsafe_ask()
    if license_ == OTHER:
        license_ = questionary.text('License', instruction='e.g. MIT, or LicenseRef-custom:', validate=_validator('license')).unsafe_ask()
    elif license_ == NONE:
        license_ = ''
    listed = questionary.confirm(
        "Include in public listings? (Shows it in Explore and search. Either way it's public.)",
        default=False,
    ).unsafe_ask()
    submit = questionary.select('Submit?', choices=['Publish', 'Cancel'], default='Publish').unsafe_ask()
    if submit != 'Publish':
        return None
    return {'name': name, 'description': description, 'license': license_, 'licenseText': None, 'listed': listed}


CANCEL = 'Cancel'


def pick_database(choices: list[tuple[str, str]], message: str) -> str | None:
    """Pick one of (rkey, label). None when the user picks Cancel."""
    import questionary

    options = [questionary.Choice(title=label, value=rkey) for rkey, label in choices]
    options.append(questionary.Choice(title=CANCEL, value=None))
    picked: str | None = questionary.select(message, choices=options).unsafe_ask()
    return picked


EDITABLE = {'name': 'Name', 'description': 'Description', 'license': 'License', 'listed': 'Listing'}


def ask_edits(current: t.Mapping[str, t.Any]) -> dict[str, t.Any] | None:
    """Like `gh pr edit` with no flags: choose fields, then edit each with its current
    value as the default. Returns the changes (see records.updated_record), or None
    when the user cancels or chooses nothing."""
    import questionary

    keys: list[str] = questionary.checkbox(
        'What would you like to edit?',
        choices=[questionary.Choice(title=label, value=key) for key, label in EDITABLE.items()],
    ).unsafe_ask()
    if not keys:
        return None
    changes: dict[str, t.Any] = {}
    if 'name' in keys:
        changes['name'] = questionary.text('Name', default=current.get('name', ''), validate=_validator('name')).unsafe_ask()
    if 'description' in keys:
        changes['description'] = questionary.text(
            'Description', default=current.get('description', ''), instruction='(empty removes it)', validate=_validator('description')
        ).unsafe_ask()
    if 'license' in keys:
        existing = current.get('license') or ''
        choices = [NONE, *LICENSES]
        if existing and existing not in choices:
            choices.append(existing)
        choices.append(OTHER)
        picked = questionary.select('License', choices=choices, default=existing or NONE).unsafe_ask()
        if picked == OTHER:
            picked = questionary.text('License', instruction='e.g. MIT, or LicenseRef-custom:', validate=_validator('license')).unsafe_ask()
        changes['license'] = '' if picked == NONE else picked
    if 'listed' in keys:
        changes['listed'] = questionary.confirm(
            "Include in public listings? (Unlisting hides it from Explore and search, but doesn't make it private.)",
            default=current.get('listed') is True,
        ).unsafe_ask()
    if questionary.select('Submit?', choices=['Save', CANCEL], default='Save').unsafe_ask() != 'Save':
        return None
    return changes
