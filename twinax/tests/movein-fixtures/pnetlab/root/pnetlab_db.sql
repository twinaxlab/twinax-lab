-- MySQL dump of pnetlab_db
CREATE TABLE `users` (
  `username` varchar(255) NOT NULL,
  `cookie` text,
  `email` text,
  `expiration` int(11) DEFAULT '-1',
  `name` text,
  `password` text NOT NULL,
  `session` int(11) DEFAULT NULL,
  `ip` text,
  `role` int(11) DEFAULT NULL,
  `folder` text,
  `html5` int(11) DEFAULT '1',
  `pod` int(11) DEFAULT NULL,
  `lab_session` int(11) DEFAULT NULL,
  `user_status` int(11) DEFAULT '1',
  `user_workspace` text,
  `max_node` int(11) DEFAULT NULL,
  `max_node_lab` int(11) DEFAULT NULL,
  PRIMARY KEY (`username`)
) ENGINE=InnoDB;
INSERT INTO `users` VALUES ('admin',NULL,'a@example.com',-1,'Admin','fcfcbba4e322bb69d53fe0f8a2b03d7f3c37ee3fb3d51864785c899aaeaaeb5d',NULL,NULL,0,'/admin',1,3,7,1,'/admin',NULL,NULL),('stud',NULL,NULL,-1,'Student','2d196c2acd92812ef99acd3dcdbb746b9a434221621e6926159493571dd8f71e',NULL,NULL,2,'/stud',1,4,NULL,0,'/stud',20,5);
CREATE TABLE `user_roles` (
  `user_role_id` int(11) NOT NULL,
  `user_role_name` text,
  `user_role_workspace` text,
  `user_role_ram` int(11) DEFAULT NULL,
  `user_role_cpu` int(11) DEFAULT NULL,
  `user_role_hdd` int(11) DEFAULT NULL
) ENGINE=InnoDB;
INSERT INTO `user_roles` VALUES (1,'administrators','/',NULL,NULL,NULL),(2,'student','/stud',8192,4,50);
CREATE TABLE `lab_sessions` (
  `lab_session_id` int(11) NOT NULL,
  `lab_session_lid` text,
  `lab_session_pod` int(11) DEFAULT NULL,
  `lab_session_joined` text,
  `lab_session_path` text,
  `lab_session_running` int(11) DEFAULT '0'
) ENGINE=InnoDB;
INSERT INTO `lab_sessions` VALUES (7,'5a6b7c8d-3333-4e5f-8a9b-0123456789ab',3,'admin','/admin/ospf.unl',0);
CREATE TABLE `node_sessions` (
  `node_session_id` int(11) NOT NULL,
  `node_session_nid` int(11) DEFAULT NULL,
  `node_session_lab` int(11) DEFAULT NULL,
  `node_session_port` int(11) DEFAULT NULL,
  `node_session_type` text,
  `node_session_pod` int(11) DEFAULT NULL
) ENGINE=InnoDB;
INSERT INTO `node_sessions` VALUES (21,1,7,32769,'qemu',3);
