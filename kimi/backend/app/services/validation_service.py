import asyncio
import json
import logging
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.models.models import ValidationTask, ValidationStatus, DataSource, MigrationTask
from app.schemas.schemas import ValidationTaskCreate, ValidationResult
from app.services.database_service import DatabaseConnection

logger = logging.getLogger(__name__)


class ValidationService:
    """数据校验服务"""
    
    @staticmethod
    async def create_validation_task(db: AsyncSession, task: ValidationTaskCreate) -> ValidationTask:
        """创建校验任务"""
        db_task = ValidationTask(**task.dict())
        db.add(db_task)
        await db.commit()
        await db.refresh(db_task)
        return db_task
    
    @staticmethod
    async def get_validation_task(db: AsyncSession, task_id: int) -> Optional[ValidationTask]:
        """获取单个校验任务"""
        result = await db.execute(select(ValidationTask).where(ValidationTask.id == task_id))
        return result.scalar_one_or_none()
    
    @staticmethod
    async def get_validation_tasks(db: AsyncSession, skip: int = 0, limit: int = 100) -> List[ValidationTask]:
        """获取校验任务列表"""
        result = await db.execute(select(ValidationTask).offset(skip).limit(limit))
        return result.scalars().all()
    
    @staticmethod
    async def start_validation_task(db: AsyncSession, task_id: int) -> bool:
        """启动校验任务"""
        task = await ValidationService.get_validation_task(db, task_id)
        if not task or task.status != ValidationStatus.PENDING:
            return False
        
        task.status = ValidationStatus.RUNNING
        task.started_at = datetime.now()
        await db.commit()
        
        # 异步执行校验任务
        asyncio.create_task(ValidationService._execute_validation(db, task_id))
        return True
    
    @staticmethod
    async def _execute_validation(db: AsyncSession, task_id: int):
        """执行校验任务"""
        try:
            async with db.begin():
                result = await db.execute(select(ValidationTask).where(ValidationTask.id == task_id))
                task = result.scalar_one_or_none()
                
                if not task or task.status != ValidationStatus.RUNNING:
                    return
                
                # 获取源和目标数据源
                source_result = await db.execute(select(DataSource).where(DataSource.id == task.source_id))
                source_ds = source_result.scalar_one_or_none()
                
                target_result = await db.execute(select(DataSource).where(DataSource.id == task.target_id))
                target_ds = target_result.scalar_one_or_none()
                
                if not source_ds or not target_ds:
                    task.status = ValidationStatus.FAILED
                    task.error_message = "源数据源或目标数据源不存在"
                    task.completed_at = datetime.now()
                    await db.commit()
                    return
                
                # 创建数据库连接
                source_conn = DatabaseConnection(
                    db_type=source_ds.db_type,
                    host=source_ds.host,
                    port=source_ds.port,
                    database=source_ds.database,
                    username=source_ds.username,
                    password=source_ds.password
                )
                
                target_conn = DatabaseConnection(
                    db_type=target_ds.db_type,
                    host=target_ds.host,
                    port=target_ds.port,
                    database=target_ds.database,
                    username=target_ds.username,
                    password=target_ds.password
                )
                
                # 测试连接
                if not await source_conn.test_connection():
                    task.status = ValidationStatus.FAILED
                    task.error_message = "源数据源连接失败"
                    task.completed_at = datetime.now()
                    await db.commit()
                    return
                
                if not await target_conn.test_connection():
                    task.status = ValidationStatus.FAILED
                    task.error_message = "目标数据源连接失败"
                    task.completed_at = datetime.now()
                    await db.commit()
                    return
                
                # 根据校验类型执行不同的校验
                if task.validation_type == "pre-migration":
                    result = await ValidationService._pre_migration_validation(source_conn, target_conn, task)
                elif task.validation_type == "post-migration":
                    result = await ValidationService._post_migration_validation(source_conn, target_conn, task)
                elif task.validation_type == "real-time":
                    result = await ValidationService._real_time_validation(source_conn, target_conn, task)
                else:
                    task.status = ValidationStatus.FAILED
                    task.error_message = "不支持的校验类型"
                    task.completed_at = datetime.now()
                    await db.commit()
                    return
                
                # 保存校验结果
                task.result = json.dumps(result.dict())
                task.status = ValidationStatus.COMPLETED
                task.completed_at = datetime.now()
                await db.commit()
                
        except Exception as e:
            logger.error(f"校验任务执行失败: {str(e)}")
            async with db.begin():
                result = await db.execute(select(ValidationTask).where(ValidationTask.id == task_id))
                task = result.scalar_one_or_none()
                if task:
                    task.status = ValidationStatus.FAILED
                    task.error_message = str(e)
                    task.completed_at = datetime.now()
                    await db.commit()
    
    @staticmethod
    async def _pre_migration_validation(source_conn: DatabaseConnection, target_conn: DatabaseConnection, task: ValidationTask) -> ValidationResult:
        """迁移前校验"""
        result = ValidationResult(
            validation_type=task.validation_type,
            source_table=task.source_table,
            target_table=task.target_table,
            start_time=datetime.now(),
            end_time=None,
            status=ValidationStatus.RUNNING
        )
        
        try:
            # 检查表是否存在
            source_tables = await source_conn.get_tables()
            target_tables = await target_conn.get_tables()
            
            source_table_exists = any(table["name"] == task.source_table for table in source_tables)
            target_table_exists = any(table["name"] == task.target_table for table in target_tables)
            
            if not source_table_exists:
                result.status = ValidationStatus.FAILED
                result.error_message = f"源表 {task.source_table} 不存在"
                return result
            
            # 检查表结构兼容性
            source_schema = await source_conn.get_table_schema(task.source_table)
            target_schema = await target_conn.get_table_schema(task.target_table)
            
            compatibility_issues = []
            
            # 检查列是否匹配
            source_columns = {col["column_name"] for col in source_schema}
            target_columns = {col["column_name"] for col in target_schema}
            
            missing_columns_in_target = source_columns - target_columns
            extra_columns_in_target = target_columns - source_columns
            
            if missing_columns_in_target:
                compatibility_issues.append(f"目标表缺少列: {', '.join(missing_columns_in_target)}")
            
            if extra_columns_in_target:
                compatibility_issues.append(f"目标表存在额外列: {', '.join(extra_columns_in_target)}")
            
            # 检查数据类型兼容性
            for source_col in source_schema:
                target_col = next((col for col in target_schema if col["column_name"] == source_col["column_name"]), None)
                if target_col:
                    # 简化的数据类型兼容性检查
                    if not ValidationService._is_data_type_compatible(source_col["data_type"], target_col["data_type"]):
                        compatibility_issues.append(f"列 {source_col['column_name']} 数据类型不兼容: 源表 {source_col['data_type']} vs 目标表 {target_col['data_type']}")
            
            result.compatibility_issues = compatibility_issues
            result.status = ValidationStatus.COMPLETED if not compatibility_issues else ValidationStatus.WARNING
            
        except Exception as e:
            result.status = ValidationStatus.FAILED
            result.error_message = f"校验失败: {str(e)}"
        
        result.end_time = datetime.now()
        return result
    
    @staticmethod
    async def _post_migration_validation(source_conn: DatabaseConnection, target_conn: DatabaseConnection, task: ValidationTask) -> ValidationResult:
        """迁移后校验"""
        result = ValidationResult(
            validation_type=task.validation_type,
            source_table=task.source_table,
            target_table=task.target_table,
            start_time=datetime.now(),
            end_time=None,
            status=ValidationStatus.RUNNING
        )
        
        try:
            # 检查记录数是否一致
            source_count = await source_conn.get_table_count(task.source_table, task.filter_condition)
            target_count = await target_conn.get_table_count(task.target_table, task.filter_condition)
            
            record_count_match = source_count == target_count
            result.record_count_match = record_count_match
            result.source_record_count = source_count
            result.target_record_count = target_count
            
            if not record_count_match:
                result.error_message = f"记录数不匹配: 源表 {source_count} vs 目标表 {target_count}"
            
            # 检查数据完整性（采样对比）
            sample_mismatches = await ValidationService._compare_data_samples(source_conn, target_conn, task)
            result.sample_mismatches = sample_mismatches
            
            result.status = ValidationStatus.COMPLETED if record_count_match and not sample_mismatches else ValidationStatus.WARNING
            
        except Exception as e:
            result.status = ValidationStatus.FAILED
            result.error_message = f"校验失败: {str(e)}"
        
        result.end_time = datetime.now()
        return result
    
    @staticmethod
    async def _real_time_validation(source_conn: DatabaseConnection, target_conn: DatabaseConnection, task: ValidationTask) -> ValidationResult:
        """实时对比校验"""
        # 复用迁移后校验逻辑
        return await ValidationService._post_migration_validation(source_conn, target_conn, task)
    
    @staticmethod
    async def _compare_data_samples(source_conn: DatabaseConnection, target_conn: DatabaseConnection, task: ValidationTask, sample_size: int = 100) -> List[Dict[str, Any]]:
        """对比数据样本"""
        mismatches = []
        
        try:
            # 获取源表和目标表的前N条记录
            source_records = await source_conn.get_sample_records(task.source_table, sample_size, task.filter_condition)
            target_records = await target_conn.get_sample_records(task.target_table, sample_size, task.filter_condition)
            
            # 对比记录
            for i, (source_rec, target_rec) in enumerate(zip(source_records, target_records)):
                if source_rec != target_rec:
                    mismatches.append({
                        "record_index": i,
                        "source_record": source_rec,
                        "target_record": target_rec
                    })
        
        except Exception as e:
            logger.error(f"数据对比失败: {str(e)}")
        
        return mismatches
    
    @staticmethod
    def _is_data_type_compatible(source_type: str, target_type: str) -> bool:
        """检查数据类型兼容性"""
        # 简化的兼容性检查，可根据实际需求扩展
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
