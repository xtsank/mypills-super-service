-- Data owned by the cabinets service. User and medicine IDs belong elsewhere.
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE TABLE cabinets (
    id uuid PRIMARY KEY, user_id uuid NOT NULL, name varchar(100) NOT NULL,
    UNIQUE (user_id,name)
);
CREATE TABLE user_medicine (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL,
    medicine_id uuid NOT NULL, cabinet_id uuid REFERENCES cabinets(id),
    date_of_manufacture date NOT NULL, medicine_name text NOT NULL, expire_months integer NOT NULL, expires_at date NOT NULL, unit_id uuid NOT NULL, quantity float NOT NULL,
    minimum_quantity real NOT NULL DEFAULT 0
);
CREATE INDEX idx_user_medicine_cabinet ON user_medicine(cabinet_id);
CREATE UNIQUE INDEX idx_user_medicine_cabinet_stock
    ON user_medicine(cabinet_id, medicine_id, date_of_manufacture) WHERE cabinet_id IS NOT NULL;
CREATE TABLE restock_items (
    id uuid PRIMARY KEY, user_id uuid NOT NULL, medicine_id uuid NOT NULL,
    medicine_name text NOT NULL, desired_quantity real NOT NULL CHECK (desired_quantity > 0), UNIQUE (user_id,medicine_id)
);
