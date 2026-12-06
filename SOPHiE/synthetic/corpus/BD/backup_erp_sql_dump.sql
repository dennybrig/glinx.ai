-- MySQL dump 10.13  Distrib 8.0.36 (mysqldump)
-- Host: srverp01  Database: erp_sintetico
DROP TABLE IF EXISTS `clientes`;
CREATE TABLE `clientes` (`cliente_id` varchar(12), `razon_social` varchar(120), `rfc` varchar(13));
INSERT INTO `clientes` VALUES ('SYN-CLI-1000','Distribuidora Portuaria','CLIX01A1X9');
CREATE TABLE `ordenes_compra` (`po_no` varchar(14), `supplier_id` varchar(12));
CREATE INDEX idx_po_sup ON `ordenes_compra` (`supplier_id`);
-- contrasena = 'notarealpassword'  (intentionally flagged)
