# Data Platform Notes

SYNTHETIC DATA - fictional company generated for the Ripple demo. Not real.

## Finance data

The Finance ETL Pipeline reads from the Billing Database every hour.

It loads the transformed records into the Financial Reporting Warehouse.

The Finance ETL Pipeline subscribes to the Message Bus to learn when a billing batch has closed.

## Ownership

The Data Lake is owned by the Data Platform Team.
