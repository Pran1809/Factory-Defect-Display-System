-- Run once as the MySQL root user, for example:
--   mysql -u root -p < database\setup_mysql.sql
-- Change CHANGE_ME to your own password and put the same password in backend\.env

CREATE DATABASE IF NOT EXISTS defect_display
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE USER IF NOT EXISTS 'defect'@'localhost' IDENTIFIED BY 'CHANGE_ME';
GRANT ALL PRIVILEGES ON defect_display.* TO 'defect'@'localhost';
FLUSH PRIVILEGES;

-- Tables are created automatically by the app (versioned migrations) when it starts.
