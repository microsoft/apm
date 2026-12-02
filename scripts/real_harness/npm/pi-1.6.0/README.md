# Pi 1.6.0 real-harness pin

`package.json` overrides `cross-spawn` to `7.1.2`. Pi 1.6.0 and its
`@earendil-works/pi-mcp` dependency pin `cross-spawn` `7.0.6`, which
[GHSA-ghv9-86vm-4v8m](https://github.com/advisories/GHSA-ghv9-86vm-4v8m)
covers (patched in `7.1.0`). `7.1.2` has the same dependencies, so only that
lock entry changes. `npm ci` verifies its `sha512` against the registry.

Drop the override when the pinned Pi version's own lock resolves
`cross-spawn` `7.1.0` or later.
