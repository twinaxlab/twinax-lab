-- MySQL dump
CREATE TABLE `users` (
  `username` varchar(255) NOT NULL,
  `cookie` text,
  `email` text,
  `expiration` int(11) NOT NULL DEFAULT '-1',
  `name` text,
  `password` text NOT NULL,
  `session` int(11) DEFAULT NULL,
  `ip` text,
  `role` text,
  `folder` text,
  `html5` int(11) DEFAULT '1',
  PRIMARY KEY (`username`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8;
INSERT INTO `users` VALUES ('admin','cookie-a','admin@example.com',-1,'Admin','85262adf74518bbb70c7cb94cd6159d91669e5a81edf1efebd543eadbda9fa2b',1733400000,'10.0.0.2','admin','/',1),('bob',NULL,'b\'o@example.com',1767225600,'Bob O''Neil','81b637d8fcd2c6da6359e6963113a1170de795e4b725b84d1e0b4cfd9ec58ce9',NULL,NULL,'user','/Bob',0);
CREATE TABLE `pods` (
  `id` int(11) NOT NULL,
  `expiration` int(11) DEFAULT '-1',
  `username` varchar(255) DEFAULT NULL,
  `lab_id` text,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB;
INSERT INTO `pods` VALUES (0,-1,'admin','8f2c1d4e-1111-4a5b-9c0d-0123456789ab'),(1,-1,'bob',NULL);
CREATE TABLE `html5` (
  `username` varchar(255) NOT NULL,
  `token` text
) ENGINE=InnoDB;
INSERT INTO `html5` VALUES ('admin','guac-token');
