---
title: Data Dictionary and Metric Definitions
---

# Data Dictionary and Metric Definitions

## Revenue

Revenue is the sum of item prices for orders that were not canceled. Freight is not included in revenue. Amounts are in Brazilian reais (R$).

## Average order value

Average order value (AOV) is revenue divided by the number of non-canceled orders.

## Delivery time

Delivery time is the number of days between purchase and delivery, for delivered orders only.

## Late delivery rate

The late delivery rate is the share of delivered orders that arrived after the estimated delivery date.

## Review score

Customers rate delivered orders from 1 (worst) to 5 (best). The average review score is the mean of those ratings.

## Order status

An order is processing until it ships, then shipped, then delivered. Canceled orders are excluded from revenue but still count as orders.

## Payment methods

Customers pay by credit_card (up to 10 installments), boleto (bank slip), debit_card or voucher. One order can be split between a voucher and a credit card.
