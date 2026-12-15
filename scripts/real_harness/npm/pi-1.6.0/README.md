# Pi 1.6.0 real-harness pin

`package.json` overrides two transitive packages that public advisories cover.
`npm ci` verifies each override's `sha512` against the registry.

## cross-spawn 7.1.2

Pi 1.6.0 and its
`@earendil-works/pi-mcp` dependency pin `cross-spawn` `7.0.6`, which
[GHSA-ghv9-86vm-4v8m](https://github.com/advisories/GHSA-ghv9-86vm-4v8m)
covers (patched in `7.1.0`). `7.1.2` has the same dependencies, so only that
lock entry changes.

Drop it when the pinned Pi version's own lock resolves `cross-spawn` `7.1.0`
or later.

## minimatch 11.0.8

Pi 1.6.0 pins `minimatch` `11.0.3`, which
[GHSA-cf2h-pxjq-68xw](https://github.com/advisories/GHSA-cf2h-pxjq-68xw)
(fixed in `11.0.7`),
[GHSA-hqmv-qgp3-jx75](https://github.com/advisories/GHSA-hqmv-qgp3-jx75) and
[GHSA-c859-jr93-m5j4](https://github.com/advisories/GHSA-c859-jr93-m5j4)
(fixed in `11.0.8`) cover. `11.0.8` needs `@isaacs/nonrecursive-glob-match`
`^1.1.0`, which the lock already resolves.

Drop it when the pinned Pi version's own lock resolves `minimatch` `11.0.8` or
later.
