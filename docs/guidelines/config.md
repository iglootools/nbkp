# Config Conventions

What the keys of nbkp's config file must respect beyond the shared rules, and
the exceptions to them. Read it before adding or renaming a field in
`nbkp/config/`. A field that a check validates also follows
[the preflight conventions](../../nbkp/preflight/guidelines.md).

## Exceptions

### Keep the SSH timeout keys in plain seconds

Overrides
[general.md › Name from the domain's vocabulary, then the surface's conventions](https://github.com/iglootools/common/blob/main/guidelines/coding/general.md#name-from-the-domains-vocabulary-then-the-surfaces-conventions):
`connect-timeout`, `server-alive-interval`, `banner-timeout`, `auth-timeout` and
`channel-timeout` are numbers of seconds, with no unit in the name and no
duration type.

**Why:** they are configuration keys users have written, and they mirror the
OpenSSH and Paramiko option names they map to; the unit is in each field's
description and the config reference.

**Retires when:** a major release accepts durations with a unit (`10s`), keeping
a bare number as seconds.
