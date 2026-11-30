---
decision: How many agents a job set over disjoint units takes, and where it splits
reach:
  - artifact: slice-rows
---
# Context bound

**Context bound.** Size an executor or sweep job over disjoint units to the fewest agents, and split at a natural boundary where one agent's growing context would cost more than another's startup (its first-turn input plus re-reads). A long run's cache reads grow with the square of its length. The bound is a split estimate, never a turn cap; plan drafts and single-author design work are exempt from the split, never from the compaction-point fit (`reference/model_ladder_evidence.md` Compaction). Compare each split with a contained unsplit job on complete-task cost and quality.
