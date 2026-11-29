# 0005: The queue is strict within a GPU type

Date: 2025-10-21
Status: accepted

## Context

Jobs wait for GPU quota. Small jobs fit into gaps that large jobs cannot use.
If the scheduler always starts whatever fits, a steady trickle of one-GPU
jobs can keep a two-GPU job waiting for ever.

## Decision

The scheduler takes pending jobs highest priority first, and oldest first
within a priority. Within one GPU type the queue is strict: if the job at the
front cannot start in this pass, no later job of that GPU type starts in this
pass either, even one small enough to fit. Jobs of other GPU types are not
held up.

A job that cannot start because there is no room for it simply waits; that
is not an attempt. A job whose launch is refused by the cloud has used one
start attempt, keeps the refusal's error text in `last_error`, and blocks its
GPU type for the rest of the pass like any other job that did not start. After
the configured number of attempts (three) it fails with `launch_failed`.

## Consequences

We sometimes leave a GPU idle for a pass that a small job could have used.
That is the price of big jobs getting their turn.
