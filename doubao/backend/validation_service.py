import json
import logging
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import create_engine, text

from main import DataSource, MigrationTask

logger = logging.getLogger(__name__)


class ValidationResult:
    """校验结果"""
    def __init__(self, validation_type: str, source_table: str, target_table: str):
        self.validation_type = validation_type
        self.source_table = source_table
        self.target_table = target_table
        self.start_time = datetime.now()
        self.end_time = None
        self.status = "running"
        self.error_message = None
        self.compatibility_issues = []
        self.record_count_match = True
        self.source_record_count = 0
        self.target_record_count = 0
        self.sample_mismatches = []
    
    def dict(self):
        return {
            "validation_type": self.validation_type,
            "source_table": self.source_table,
            "target_table": self.target_table,
            "start_time": self.start_time.isoformat(),
            "end_time": self.end_time.isoformat() if self.end_time else None,
            "status": self.status,
            "error_message": self.error_message,
            "compatibility_issues": self.compatibility_issues,
            "record_count_match": self.record_count_match,
            "source_record_count": self.source_record_count,
            "target_record_count": self.target_record_count,
            "sample_mismatches": self.sample_mismatches
        }


class ValidationService:
    """数据校验服务"""
    
    @staticmethod
    def _get_database_connection(source: DataSource):
        """创建数据库连接"""
        if source.type == "mysql":
            engine = create_engine(f"mysql+pymysql://{source.username}:{source.password}@{source.host}:{source.port}/{source.database}")
        elif source.type == "sqlserver":
            engine = create_engine(f"mssql+pyodbc://{source.username}:{source.password}@{source.host},{source.port}/{source.database}?driver=ODBC+Driver+17+for+SQL+Server")
        else:
            raise ValueError(f"不支持的数据库类型: {source.type}")
        return engine.connect()
    
    @staticmethod
    def _get_table_schema(conn, table_name: str, db_type: str) -> List[Dict[str, Any]]:
        """获取表结构"""
        try:
            if db_type == "mysql":
                result = conn.execute(text(f"DESCRIBE {table_name}")).fetchall()
                schema = []
                for row in result:
                    schema.append({
                        "column_name": row[0],
                        "data_type": row[1],
                        "is_nullable": row[2] == "YES",
                        "default_value": row[4],
                        "is_primary_key": row[3] == "PRI"
                    })
                return schema
                
            elif db_type == "sqlserver":
                result = conn.execute(text(f"SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = '{table_name}'")).fetchall()
                schema = []
                for row in result:
                    schema.append({
                        "column_name": row[0],
                        "data_type": row[1],
                        "is_nullable": row[2] == "YES",
                        "default_value": row[3],
                        "is_primary_key": False  # 需要额外查询主键信息
                    })
                return schema
                
        except Exception as e:
            logger.error(f"获取表结构失败: {str(e)}")
            return []
    
    @staticmethod
    def _get_table_count(conn, table_name: str, filter_condition: Optional[str] = None) -> int:
        """获取表记录数"""
        try:
            query = f"SELECT COUNT(*) FROM {table_name}"
            if filter_condition:
                query += f" WHERE {filter_condition}"
            result = conn.execute(text(query)).fetchone()
            return result[0]
        except Exception as e:
            logger.error(f"获取表记录数失败: {str(e)}")
            return 0
    
    @staticmethod
    def _is_data_type_compatible(source_type: str, target_type: str) -> bool:
        """检查数据类型兼容性"""
        type_mapping = {
            "int": ["int", "bigint", "smallint", "integer"],
            "bigint": ["bigint", "int", "integer"],
            "varchar": ["varchar", "text", "string"],
            "text": ["text", "varchar", "string"],
            "datetime": ["datetime", "timestamp", "date"],
            "date": ["date", "datetime", "timestamp"]
        }
        
        source_type = source_type.lower()
        target_type = target_type.lower()
        
        if source_type == target_type:
            return True
        
        for base_type, compatible_types in type_mapping.items():
            if source_type in compatible_types and target_type in compatible_types:
                return True
        
        return False
    
    @staticmethod
    def pre_migration_validation(source: DataSource, target: DataSource, table_names: str) -> ValidationResult:
        """迁移前校验"""
        result = ValidationResult("pre-migration", table_names, table_names)
        
        try:
            # 创建数据库连接
            source_conn = ValidationService._get_database_connection(source)
            target_conn = ValidationService._get_database_connection(target)
            
            # 检查每个表的兼容性
            tables = table_names.split(",") if table_names else []
            
            for table_name in tables:
                table_name = table_name.strip()
                if not table_name:
                    continue
                
                # 检查表是否存在
                source_schema = ValidationService._get_table_schema(source_conn, table_name, source.type)
                target_schema = ValidationService._get_table_schema(target_conn, table_name, target.type)
                
                if not source_schema:
                    result.status = "failed"
                    result.error_message = f"源表 {table_name} 不存在"
                    break
                
                if not target_schema:
                    result.status = "failed"
                    result.error_message = f"目标表 {table_name} 不存在"
                    break
                
                # 检查列兼容性
                source_columns = {col["column_name"] for col in source_schema}
                target_columns = {col["column_name"] for col in target_schema}
                
                missing_columns_in_target = source_columns - target_columns
                extra_columns_in_target = target_columns - source_columns
                
                if missing_columns_in_target:
                    result.compatibility_issues.append(f"表 {table_name} 目标表缺少列: {', '.join(missing_columns_in_target)}")
                
                if extra_columns_in_target:
                    result.compatibility_issues.append(f"表 {table_name} 目标表存在额外列: {', '.join(extra_columns_in_target)}")
                
                # 检查数据类型兼容性
                for source_col in source_schema:
                    target_col = next((col for col in target_schema if col["column_name"] == source_col["column_name"]), None)
                    if target_col:
                        if not ValidationService._is_data_type_compatible(source_col["data_type"], target_col["data_type"]):
                            result.compatibility_issues.append(f"表 {table_name} 列 {source_col['column_name']} 数据类型不兼容: 源表 {source_col['data_type']} vs 目标表 {target_col['data_type']}")
            
            if result.status == "running":
                result.status = "completed" if not result.compatibility_issues else "warning"
            
        except Exception as e:
            result.status = "failed"
            result.error_message = f"校验失败: {str(e)}"
        finally:
            result.end_time = datetime.now()
        
        return result
    
    @staticmethod
    def post_migration_validation(source: DataSource, target: DataSource, table_names: str) -> ValidationResult:
        """迁移后校验"""
        result = ValidationResult("post-migration", table_names, table_names)
        
        try:
            # 创建数据库连接
            source_conn = ValidationService._get_database_connection(source)
            target_conn = ValidationService._get_database_connection(target)
            
            # 检查每个表的记录数
            tables = table_names.split(",") if table_names else []
            
            for table_name in tables:
                table_name = table_name.strip()
                if not table_name:
                    continue
                
                # 检查记录数
                source_count = ValidationService._get_table_count(source_conn, table_name)
                target_count = ValidationService._get_table_count(target_conn, table_name)
                
                result.source_record_count += source_count
                result.target_record_count += target_count
                
                if source_count != target_count:
                    result.record_count_match = False
                    result.compatibility_issues.append(f"表 {table_name} 记录数不匹配: 源表 {source_count} vs 目标表 {target_count}")
            
            result.status = "completed" if result.record_count_match and not result.compatibility_issues else "warning"
            
        except Exception as e:
            result.status = "failed"
            result.error_message = f"校验失败: {str(e)}"
        finally:
            result.end_time = datetime.now()
        
        return result
    
    @staticmethod
    def real_time_validation(source: DataSource, target: DataSource, table_names: str) -> ValidationResult:
        """实时对比校验"""
        return ValidationService.post_migration_validation(source, target, table_names)
