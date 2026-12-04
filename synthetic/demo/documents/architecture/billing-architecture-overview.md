# Billing Architecture Overview

SYNTHETIC DATA - fictional company generated for the Ripple demo. Not real.

## Purpose

This note describes how billing works at Kestrel Ridge Retail today, ahead of the proposal to retire BillTrack.

## Core components

The Legacy Billing System is the system of record for every customer charge.

The Billing API depends on the Legacy Billing System for every read and write.

The Billing API also calls the Subscription Service to fetch plan details before pricing an invoice line.

Because the Subscription Service depends on the Billing API as well, the two must be released together.

BillTrack writes an audit trail to the Audit Logging Service for every posted charge.

## Downstream consumers

The Invoice Generator reads open charges from the Legacy Billing System each night.

The Revenue Recognition Engine pulls subscription schedules from the Subscription Service.
