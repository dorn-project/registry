# Registry verification pins

`golden-test.pin` verifies only `examples/golden/`. Its Ed25519 seed is
public: 32 bytes of decimal 42. Never trust it for production.

`staging.pub` is the pin for pre-release snapshots of the real registry.
Its seed is restricted to the staging signer; do not use this pin in a
production release. It is separate from the public golden test seed.

Production pins are not provisioned. Once authorized, put each
independently verified public pin in `production/*.pin`, one pin per
file. These are maintainer/CI verification inputs. Registry clients still
obtain trust roots out of band, never from files served by the registry.
Changes to the production pins require separate maintainer review.
