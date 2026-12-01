---
type: Reference
title: Test Writing Conventions
description: Five conventions for writing tests that explain a failure through their names, setup, actions, and assertions.
tags:
  - architecture
  - testing
  - test-design
---

# Test Writing Conventions

Write each test for the person who will investigate its failure. From the test
name and body, they should be able to tell what happened, what should have
happened, and why. Apply these conventions when writing and reviewing unit,
integration, and end-to-end tests, including tests of repository tooling.

## Name the condition and expected outcome

Choose a name that identifies the broken guarantee in test-runner output,
such as `rejects a dependency cycle between two modules`. Give independently
failing behaviors their own named cases. An allowed import and its closest
denied alternative can share a case when the comparison illustrates one rule.

## Keep the facts that explain the outcome in the test

Arrange the relevant state, perform the action, then assert the result in
reading order. A test for a dependency cycle between two modules should show
both edges. Repeat a few lines of setup when that lets someone understand a
case on its own.

## Use helpers for mechanics

Let helpers create temporary directories, start a browser, or clean up
resources. Pass scenario-specific values at the call site and keep meaningful
interactions with the system visible in the test. For example, an end-to-end
test for a denied refund should show the user's permission, the refund attempt,
and what the user sees. A fixture can handle opening the browser session.

## Use concrete inputs and independently known expectations

Choose inputs whose consequences a reader can check directly. State the
expected result using a literal or another value known from the contract.
For example, point a link at `missing/index.md` and assert that the validator
reports a missing target at that path. An unrelated error should fail the
assertion. Computing the expectation with the code under test can let the
same mistake appear on both sides.

## Treat difficult unit-test setup as design feedback

If testing one decision requires constructing several unrelated services,
inspect the production interface before adding another fixture builder. Ask
which dependencies the decision actually uses. For example, if checking refund
eligibility requires a mail client, consider whether sending the notification
belongs in the caller that acts on the decision.
