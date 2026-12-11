"""Rules for device and stream names.

Both names become part of the recording file names
(``recording_<ts>_<device>_<stream>.csv``) and of the GUI's
``device:stream:signal`` preview keys. So a name must be usable inside a
Windows file name and must not contain ``:``, and names must be unique
**ignoring case**, because Windows file names are case-insensitive.

Pure standard library, shared by plugins, backend and GUI (like
``logging_setup``).
"""

# Characters Windows does not allow in file names (':' is also the GUI's
# signal key separator).
FORBIDDEN_NAME_CHARS = '<>:"/\\|?*'


def name_problem(name: str) -> str | None:
    """Return why ``name`` can't be a device or stream name, or None if it can.

    The text completes a sentence such as ``"Device name 'x' ..."``.
    """
    if not name or not name.strip():
        return "must not be empty"
    forbidden = [char for char in FORBIDDEN_NAME_CHARS if char in name]
    if forbidden:
        return "must not contain " + " ".join(f"'{char}'" for char in forbidden)
    if any(ord(char) < 32 for char in name):
        return "must not contain control characters"
    return None
