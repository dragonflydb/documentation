---
description: "Write and run Lua scripts in Dragonfly using a Redis-compatible scripting interface."
sidebar_position: 5
---

# Scripting with Lua

Dragonfly allows users to execute scripts written in [Lua](https://lua.org). Its interface for managing and writing scripts its compatible with the [interface provided by Redis](https://valkey.io/topics/eval-intro/).

Dragonfly uses Lua version 5.4.

With `--lua_max_stall_ms` set to a positive value, Dragonfly aborts a script that has not written data or published a message yet
once it keeps its thread busy without yielding for longer than that many milliseconds.
The client gets `ERR Error running script (call to <sha>): Script killed: blocked its thread for too long`.
The flag is `0`, which disables the check, by default.

## Script flags

Dragonfly provides additional flexibility with special script flags. By default, none are set.

Flags can be configured in multiple ways:

#### 1. Inside the script source code

```lua
--!df flags=allow-undeclared-keys
-- script body below
```

#### 2. As default flags

Default flags are applied to all scripts and can be provided as an argument to Dragonfly.

`./dragonfly --default_lua_flags=allow-undeclared-keys`


#### 3. With `SCRIPT FLAGS` command

Flags can be set for a script by its SHA.

`SCRIPT FLAGS sha1 allow-undeclared-keys`

This command can be called even **before the script is loaded**. This makes it possible to patch scripts used by frameworks or side applications.

First, determine what SHAs are used by the framework/application. This can be done with the `SCRIPT LIST` command. Then, before starting the framework/application, call `SCRIPT FLAGS sha1 [flags ...]` for all required scripts with the desired flags.

### Allowing undeclared keys

Dragonfly forbids accessing undeclared keys from scripts and returns the following error:

```
script tried accessing undeclared key
```

To allow accessing any keys, including undeclared, the flag `allow-undeclared-keys` should be used.
This option is disabled by default because unpredictability, atomicity and multithreading don't mix well. If enabled, Dragonfly has to stop all other operations when the script is running.

## Sandbox restrictions

Dragonfly's Lua environment runs in a restricted sandbox. The following restrictions apply:

- The `load()` function is restricted to text mode only (binary chunks are not accepted).
- The table of global variables and library tables, such as `string`, `math`, `table`, and `redis`, are read-only. Scripts cannot assign global names or modify fields in these libraries, but they can shadow global names with local variables and modify local variables and elements of `KEYS` and `ARGV`.
- The built-in `rawset`, `setmetatable`, and `getmetatable` functions are protected against modifying or reading the metatable of the global environment (`_G`). Calling `rawset` or `setmetatable` on `_G` fails, while `getmetatable(_G)` raises `Script attempted to access metatable of global environment`.
- The `cjson.encode()` and `cjson.decode()` functions accept at most 50 levels of nesting.
- The `dragonfly.randstr()` helper validates its input size argument and rejects values that exceed allowed limits.
