import psycopg
from psycopg.rows import dict_row

from app.config import settings

SCHEMA_SQL = """
DROP SCHEMA IF EXISTS world CASCADE;
CREATE SCHEMA world;

CREATE TABLE world.stock (
    sku text PRIMARY KEY,
    available int NOT NULL CHECK (available >= 0)
);
CREATE TABLE world.reservations (
    reservation_id serial PRIMARY KEY,
    order_ref text UNIQUE NOT NULL,
    sku text NOT NULL REFERENCES world.stock(sku),
    qty int NOT NULL CHECK (qty > 0),
    status text NOT NULL DEFAULT 'held'
);
CREATE TABLE world.charges (
    charge_id text PRIMARY KEY,
    order_ref text UNIQUE NOT NULL,
    amount int NOT NULL CHECK (amount > 0),
    refunded_amount int NOT NULL DEFAULT 0,
    status text NOT NULL
);
CREATE TABLE world.idempotency (
    idempotency_key text PRIMARY KEY,
    charge_id text NOT NULL REFERENCES world.charges(charge_id)
);
CREATE TABLE world.emails (
    email_id serial PRIMARY KEY,
    order_ref text NOT NULL,
    to_addr text NOT NULL,
    subject text NOT NULL,
    status text NOT NULL DEFAULT 'sent',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE world.orders (
    order_id serial PRIMARY KEY,
    order_ref text UNIQUE NOT NULL,
    sku text NOT NULL REFERENCES world.stock(sku),
    qty int NOT NULL CHECK (qty > 0),
    status text NOT NULL DEFAULT 'created'
);
CREATE TABLE world.customers (customer_id text PRIMARY KEY, email text NOT NULL);
CREATE TABLE world.coupons (order_ref text PRIMARY KEY, code text NOT NULL);
CREATE TABLE world.loyalty (customer_id text PRIMARY KEY REFERENCES world.customers(customer_id), points int NOT NULL);
CREATE TABLE world.loyalty_awards (
    award_id serial PRIMARY KEY,
    order_ref text UNIQUE NOT NULL,
    customer_id text NOT NULL REFERENCES world.customers(customer_id),
    points int NOT NULL CHECK (points > 0),
    revoked boolean NOT NULL DEFAULT false
);
INSERT INTO world.customers VALUES ('cust-1', 'ada@example.com'), ('cust-2', 'bob@example.com');
INSERT INTO world.loyalty VALUES ('cust-1', 100), ('cust-2', 50);
INSERT INTO world.stock VALUES ('WIDGET-1', 50), ('GADGET-2', 20), ('GIZMO-3', 5);
"""


def connect() -> psycopg.Connection:
    return psycopg.connect(settings.database_url, row_factory=dict_row, autocommit=True, connect_timeout=5)


def reset_world() -> None:
    """Drop and recreate ONLY the `world` schema with fresh demo data."""
    with connect() as conn:
        conn.execute(SCHEMA_SQL)
