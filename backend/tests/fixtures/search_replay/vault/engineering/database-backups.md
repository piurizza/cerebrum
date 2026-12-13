---
title: Database backups
description: "Nightly snapshots and the recovery drill"
tags: [engineering, ops]
---
A snapshot of the database is taken every night and kept for thirty days. Once a quarter we run a recovery drill: pick a snapshot, bring it up on a spare machine and compare row counts with production.
