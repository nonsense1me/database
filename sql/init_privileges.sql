-- Run with a MySQL administrator through: python .vscode/setup_database.py
-- The setup program supplies the password parameter and creates/migrates the tables.
CREATE DATABASE IF NOT EXISTS hospital_registration CHARACTER SET utf8mb4;
CREATE USER IF NOT EXISTS 'hospital_app'@'127.0.0.1' IDENTIFIED BY %s;
GRANT SELECT, INSERT, UPDATE ON hospital_registration.* TO 'hospital_app'@'127.0.0.1';
-- After schema setup
GRANT DELETE ON hospital_registration.patients TO 'hospital_app'@'127.0.0.1';
