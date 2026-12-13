---
title: Flaky tests
description: "Tests that fail at random"
tags: [engineering, ci]
---
A test that sometimes passes and sometimes does not is quarantined: it moves to a separate job that does not block merging, and an issue is opened. Common causes are timing, shared state and network calls.
