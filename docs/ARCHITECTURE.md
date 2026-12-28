# Architecture

The initial implementation is a modular Python package. The roadmap's proposed service boundaries will be introduced incrementally rather than represented by empty microservices.

The domain module defines typed, exact financial values and scope. The risk module uses immutable, reconciled snapshots; its single-process reservation book is an offline reference for tests, not a persistent balance or financial authority. A decision is not an order authorization. The risk module consumes validated domain objects and returns a deterministic decision. Research and interface layers must never mutate risk or financial state directly. A durable PostgreSQL reservation and accounting authority is a later prerequisite to any real execution integration.

Only offline and paper evaluation is enabled in this slice. Demo and live remain unavailable. The initial risk calculation is limited to AUD-denominated linear spot proposals and does not attempt to price derivatives, funding, foreign exchange or leverage. Unqualified instruments and environments must fail closed.

The roadmap is the source for wider service boundaries. Updates to the architectural decisions should document the reason, alternatives considered, and implications for testing and security.
