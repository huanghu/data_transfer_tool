import asyncio
import json
import logging
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.models.models import ValidationTask, ValidationStatus, DataSource, MigrationTask, ValidationType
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
    async def start_validation(db: AsyncSession, task_id: int):
        """启动校验任务"""
        from fastapi import HTTPException
        from sqlalchemy import update
        
        try:
            async with db.begin():
                result = await db.execute(select(ValidationTask).where(ValidationTask.id == task_id))
                task = result.scalar_one_or_none()
                
                if not task:
                    raise HTTPException(status_code=404, detail="校验任务不存在")
                
                if task.status != ValidationStatus.PENDING:
                    raise HTTPException(status_code=400, detail="校验任务已开始或已完成")
                
                # 更新任务状态
                task.status = ValidationStatus.RUNNING
                task.start_time = datetime.now()
                await db.commit()
            
            # 执行校验任务
            validation_result = await ValidationService._execute_task(task)
            
            # 更新任务结果
            async with db.begin():
                await db.execute(
                    update(ValidationTask)
                    .where(ValidationTask.id == task_id)
                    .values(
                        status=validation_result.status,
                        end_time=validation_result.end_time,
                        duration=validation_result.duration,
                        error_message=validation_result.error_message
                    )
                )
                await db.commit()
            
        except HTTPException:
            raise
        except Exception as e:
            # 回滚事务
            await db.rollback()
            logger.error(f"启动校验任务失败: {str(e)}")
            raise HTTPException(status_code=500, detail=f"启动校验任务失败: {str(e)}")
    
    @staticmethod
    async def _execute_task(task: ValidationTask) -> ValidationResult:
        """执行校验任务"""
        result = ValidationResult()
        result.start_time = datetime.now()
        
        try:
            # 获取数据库连接
            source_conn = await DatabaseConnection.get_connection(task.source_database_id)
            target_conn = await DatabaseConnection.get_connection(task.target_database_id)
            
            # 执行校验
            if task.validation_type == ValidationType.MIGRATION_PRE:
                await ValidationService._pre_migration_validation(source_conn, target_conn, task, result)
            elif task.validation_type == ValidationType.MIGRATION_POST:
                await ValidationService._post_migration_validation(source_conn, target_conn, task, result)
            elif task.validation_type == ValidationType.REAL_TIME:
                await ValidationService._real_time_validation(source_conn, target_conn, task, result)
            
            # 生成校验报告
            await ValidationService._generate_validation_report(task, result)
            
            result.status = ValidationStatus.SUCCESS if result.mismatched_records == 0 and result.missing_in_target == 0 and result.missing_in_source == 0 else ValidationStatus.FAILED
            
            # 发送告警通知
            await ValidationService._send_alert(task, result)
            
        except Exception as e:
            result.status = ValidationStatus.ERROR
            result.error_message = str(e)
            logger.error(f"校验任务执行失败: {str(e)}")
        
        finally:
            result.end_time = datetime.now()
            result.duration = (result.end_time - result.start_time).total_seconds()
            
            # 关闭数据库连接
            if 'source_conn' in locals():
                await source_conn.close()
            if 'target_conn' in locals():
                await target_conn.close()
        
        return result
    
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
            
            # 检查数据完整性（根据任务配置选择对比方式）
            if task.validation_mode == "full":
                # 全表对比
                mismatches = await ValidationService._compare_full_table(source_conn, target_conn, task)
                result.full_table_mismatches = mismatches
            else:
                # 采样对比
                mismatches = await ValidationService._compare_data_samples(source_conn, target_conn, task)
                result.sample_mismatches = mismatches
            
            result.status = ValidationStatus.COMPLETED if record_count_match and not mismatches else ValidationStatus.WARNING
            
        except Exception as e:
            result.status = ValidationStatus.FAILED
            result.error_message = f"校验失败: {str(e)}"
        
        result.end_time = datetime.now()
        return result
    
    @staticmethod
    async def _real_time_validation(source_conn: DatabaseConnection, target_conn: DatabaseConnection, task: ValidationTask, result: ValidationResult) -> None:
        """实时数据对比"""
        try:
            # 检查表是否存在
            source_tables = await source_conn.get_table_list()
            target_tables = await target_conn.get_table_list()
            
            if task.source_table not in source_tables:
                result.error_message = f"源表 {task.source_table} 不存在"
                result.status = ValidationStatus.FAILED
                return
            
            if task.target_table not in target_tables:
                result.error_message = f"目标表 {task.target_table} 不存在"
                result.status = ValidationStatus.FAILED
                return
            
            # 获取表结构
            source_schema = await source_conn.get_table_schema(task.source_table)
            target_schema = await target_conn.get_table_schema(task.target_table)
            
            # 检查列兼容性
            source_columns = [col["column_name"] for col in source_schema]
            target_columns = [col["column_name"] for col in target_schema]
            
            missing_columns = [col for col in source_columns if col not in target_columns]
            if missing_columns:
                result.data_type_mismatches = [f"目标表缺少列: {col}" for col in missing_columns]
                result.schema_compatibility = False
            else:
                result.schema_compatibility = True
                result.data_type_mismatches = []
                
            # 检查数据类型兼容性
            for source_col in source_schema:
                target_col = next((col for col in target_schema if col["column_name"] == source_col["column_name"]), None)
                if target_col and not ValidationService._is_data_type_compatible(source_col["data_type"], target_col["data_type"]):
                    result.data_type_mismatches.append(
                        f"列 {source_col['column_name']} 数据类型不兼容: {source_col['data_type']} -> {target_col['data_type']}"
                    )
            
            # 获取记录数
            source_count = await source_conn.get_record_count(task.source_table, task.filter_condition)
            target_count = await target_conn.get_record_count(task.target_table, task.filter_condition)
            
            result.total_records = source_count
            result.matched_records = min(source_count, target_count)
            result.mismatched_records = abs(source_count - target_count)
            result.record_count_mismatch = source_count != target_count
            
            # 对比数据
            if result.schema_compatibility and not result.record_count_mismatch:
                # 选择对比模式
                validation_mode = ValidationService._determine_validation_mode(task)
                
                if validation_mode == 'full':
                    # 全表对比
                    result.data_mismatches = await ValidationService._compare_full_table(source_conn, target_conn, task)
                else:
                    # 采样对比
                    result.data_mismatches = await ValidationService._compare_data_samples(source_conn, target_conn, task)
                
                result.mismatched_records = len(result.data_mismatches)
                result.matched_records = source_count - result.mismatched_records
            
            # 检查目标表中是否有多余记录
            if result.schema_compatibility and not result.record_count_mismatch:
                # 检查目标表中是否有多余记录
                result.missing_in_source = await ValidationService._check_missing_in_source(source_conn, target_conn, task)
        
        except Exception as e:
            logger.error(f"实时对比失败: {str(e)}")
            result.error_message = str(e)
            result.status = ValidationStatus.ERROR
    
    @staticmethod
    async def _compare_full_table(source_conn: DatabaseConnection, target_conn: DatabaseConnection, task: ValidationTask) -> List[Dict[str, Any]]:
        """全表对比数据"""
        mismatches = []
        
        try:
            # 获取表结构
            source_schema = await source_conn.get_table_schema(task.source_table)
            target_schema = await target_conn.get_table_schema(task.target_table)
            
            # 获取主键列
            primary_keys = [col["column_name"] for col in source_schema if col["is_primary_key"]]
            
            if not primary_keys:
                # 没有主键，无法进行全表对比
                logger.warning(f"表 {task.source_table} 没有主键，无法进行全表对比")
                return mismatches
            
            # 分页获取记录
            page_size = 1000
            offset = 0
            
            while True:
                # 获取源表记录
                source_records = await source_conn.get_paged_records(task.source_table, page_size, offset, task.filter_condition)
                
                if not source_records:
                    break
                
                # 根据主键获取目标表对应记录
                for source_rec in source_records:
                    # 构建主键条件
                    pk_conditions = []
                    for pk in primary_keys:
                        pk_value = source_rec[pk]
                        if isinstance(pk_value, str):
                            pk_conditions.append(f"{pk} = '{pk_value}'")
                        else:
                            pk_conditions.append(f"{pk} = {pk_value}")
                    
                    pk_condition = " AND ".join(pk_conditions)
                    
                    # 获取目标表记录
                    target_records = await target_conn.get_paged_records(task.target_table, 1, 0, pk_condition)
                    
                    if not target_records:
                        # 目标表中缺少该记录
                        mismatches.append({
                            "type": "missing_in_target",
                            "primary_keys": pk_conditions,
                            "source_record": source_rec,
                            "target_record": None
                        })
                        continue
                    
                    target_rec = target_records[0]
                    
                    # 对比记录
                    if source_rec != target_rec:
                        # 找出具体差异
                        diffs = []
                        for column in source_schema:
                            col_name = column["column_name"]
                            if source_rec.get(col_name) != target_rec.get(col_name):
                                diffs.append({
                                    "column": col_name,
                                    "source_value": source_rec.get(col_name),
                                    "target_value": target_rec.get(col_name)
                                })
                        
                        mismatches.append({
                            "type": "data_mismatch",
                            "primary_keys": pk_conditions,
                            "differences": diffs,
                            "source_record": source_rec,
                            "target_record": target_rec
                        })
                
                offset += page_size
        
        except Exception as e:
            logger.error(f"全表对比失败: {str(e)}")
        
        return mismatches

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
                    # 找出具体差异
                    diffs = []
                    for key in source_rec.keys():
                        if source_rec.get(key) != target_rec.get(key):
                            diffs.append({
                                "column": key,
                                "source_value": source_rec.get(key),
                                "target_value": target_rec.get(key)
                            })
                    
                    mismatches.append({
                        "record_index": i,
                        "differences": diffs,
                        "source_record": source_rec,
                        "target_record": target_rec
                    })
        
        except Exception as e:
            logger.error(f"数据对比失败: {str(e)}")
        
        return mismatches
        
    @staticmethod
    async def _check_missing_in_source(source_conn: DatabaseConnection, target_conn: DatabaseConnection, task: ValidationTask) -> int:
        """检查目标表中是否有多余的记录"""
        missing_count = 0
        
        try:
            # 获取表结构
            source_schema = await source_conn.get_table_schema(task.source_table)
            
            # 获取主键列
            primary_keys = [col["column_name"] for col in source_schema if col["is_primary_key"]]
            
            if not primary_keys:
                # 没有主键，无法进行检查
                logger.warning(f"表 {task.source_table} 没有主键，无法检查多余记录")
                return missing_count
            
            # 分页获取目标表记录
            page_size = 1000
            offset = 0
            
            while True:
                # 获取目标表记录
                target_records = await target_conn.get_paged_records(task.target_table, page_size, offset, task.filter_condition)
                
                if not target_records:
                    break
                
                # 根据主键检查源表中是否存在
                for target_rec in target_records:
                    # 构建主键条件
                    pk_conditions = []
                    for pk in primary_keys:
                        pk_value = target_rec[pk]
                        if isinstance(pk_value, str):
                            pk_conditions.append(f"{pk} = '{pk_value}'")
                        else:
                            pk_conditions.append(f"{pk} = {pk_value}")
                    
                    pk_condition = " AND ".join(pk_conditions)
                    
                    # 检查源表中是否存在
                    source_records = await source_conn.get_paged_records(task.source_table, 1, 0, pk_condition)
                    
                    if not source_records:
                        # 源表中缺少该记录
                        missing_count += 1
                
                offset += page_size
        
        except Exception as e:
            logger.error(f"检查多余记录失败: {str(e)}")
        
        return missing_count
    
    @staticmethod
    def _determine_validation_mode(task: ValidationTask) -> str:
        """确定校验模式"""
        # 检查任务参数中是否指定了校验模式
        if hasattr(task, 'validation_mode') and task.validation_mode:
            return task.validation_mode
        
        # 根据任务类型自动选择校验模式
        if task.validation_type == ValidationType.MIGRATION_PRE:
            return 'pre_migration'
        elif task.validation_type == ValidationType.MIGRATION_POST:
            # 默认使用采样对比
            return 'sample'
        elif task.validation_type == ValidationType.REAL_TIME:
            return 'full'
        else:
            return 'sample'

    @staticmethod
    async def _generate_validation_report(task: ValidationTask, result: ValidationResult) -> None:
        """生成校验报告"""
        try:
            # 创建报告内容
            report_content = {
                "task_info": {
                    "id": task.id,
                    "name": task.name,
                    "description": task.description,
                    "validation_type": task.validation_type.value,
                    "validation_mode": task.validation_mode,
                    "source_table": task.source_table,
                    "target_table": task.target_table,
                    "filter_condition": task.filter_condition
                },
                "summary": {
                    "status": result.status.value,
                    "start_time": result.start_time.isoformat() if result.start_time else None,
                    "end_time": result.end_time.isoformat() if result.end_time else None,
                    "duration_seconds": (result.end_time - result.start_time).total_seconds() if result.start_time and result.end_time else None,
                    "total_records": result.total_records,
                    "matched_records": result.matched_records,
                    "mismatched_records": result.mismatched_records,
                    "missing_in_target": result.missing_in_target,
                    "missing_in_source": result.missing_in_source
                },
                "details": {
                    "schema_compatibility": result.schema_compatibility,
                    "data_type_mismatches": result.data_type_mismatches,
                    "record_count_mismatch": result.record_count_mismatch,
                    "data_mismatches": result.data_mismatches
                }
            }
            
            # 更新任务结果
            task.report = report_content
            task.status = result.status
            task.end_time = result.end_time
            task.duration = result.duration
            task.total_records = result.total_records
            task.matched_records = result.matched_records
            task.mismatched_records = result.mismatched_records
            task.missing_in_target = result.missing_in_target
            task.missing_in_source = result.missing_in_source
            task.schema_compatibility = result.schema_compatibility
            task.data_type_mismatches = result.data_type_mismatches
            task.record_count_mismatch = result.record_count_mismatch
            task.data_mismatches = result.data_mismatches
            
            # 保存到数据库
            await task.save()
            
            logger.info(f"校验报告已生成并保存: {task.id}")
        
        except Exception as e:
            logger.error(f"生成校验报告失败: {str(e)}")

    @staticmethod
    def _is_data_type_compatible(source_type: str, target_type: str) -> bool:
        """检查数据类型兼容性"""
        # 扩展的数据类型兼容性检查
        type_mapping = {
            # 整数类型
            "int": ["int", "bigint", "smallint", "integer", "tinyint", "mediumint"],
            "bigint": ["bigint", "int", "integer", "smallint", "tinyint", "mediumint"],
            "smallint": ["smallint", "int", "bigint", "integer", "tinyint", "mediumint"],
            "integer": ["integer", "int", "bigint", "smallint", "tinyint", "mediumint"],
            "tinyint": ["tinyint", "int", "bigint", "smallint", "integer", "mediumint"],
            "mediumint": ["mediumint", "int", "bigint", "smallint", "integer", "tinyint"],
            
            # 浮点数类型
            "float": ["float", "double", "real", "decimal", "numeric"],
            "double": ["double", "float", "real", "decimal", "numeric"],
            "real": ["real", "float", "double", "decimal", "numeric"],
            "decimal": ["decimal", "numeric", "float", "double", "real"],
            "numeric": ["numeric", "decimal", "float", "double", "real"],
            
            # 字符串类型
            "varchar": ["varchar", "text", "string", "char", "nchar", "nvarchar", "ntext"],
            "text": ["text", "varchar", "string", "char", "nchar", "nvarchar", "ntext"],
            "string": ["string", "varchar", "text", "char", "nchar", "nvarchar", "ntext"],
            "char": ["char", "varchar", "text", "string", "nchar", "nvarchar", "ntext"],
            "nchar": ["nchar", "char", "varchar", "text", "string", "nvarchar", "ntext"],
            "nvarchar": ["nvarchar", "varchar", "text", "string", "nchar", "char", "ntext"],
            "ntext": ["ntext", "text", "varchar", "string", "nchar", "nvarchar", "char"],
            
            # 日期时间类型
            "datetime": ["datetime", "timestamp", "date", "time", "datetime2", "smalldatetime"],
            "timestamp": ["timestamp", "datetime", "date", "time", "datetime2", "smalldatetime"],
            "date": ["date", "datetime", "timestamp", "time", "datetime2", "smalldatetime"],
            "time": ["time", "datetime", "timestamp", "date", "datetime2", "smalldatetime"],
            "datetime2": ["datetime2", "datetime", "timestamp", "date", "time", "smalldatetime"],
            "smalldatetime": ["smalldatetime", "datetime", "timestamp", "date", "time", "datetime2"],
            
            # 二进制类型
            "binary": ["binary", "varbinary", "blob", "image"],
            "varbinary": ["varbinary", "binary", "blob", "image"],
            "blob": ["blob", "binary", "varbinary", "image"],
            "image": ["image", "binary", "varbinary", "blob"],
            
            # 布尔类型
            "boolean": ["boolean", "bool", "bit"]
        }
        
        source_type = source_type.lower()
        target_type = target_type.lower()
        
        # 直接匹配
        if source_type == target_type:
            return True
        
        # 检查类型映射
        for base_type, compatible_types in type_mapping.items():
            if source_type in compatible_types and target_type in compatible_types:
                return True
        
        # 特殊情况处理：MySQL的ENUM和SET类型
        if source_type.startswith("enum") or source_type.startswith("set"):
            return target_type in ["varchar", "text", "string"]
        
        return False

    @staticmethod
    async def _send_alert(task: ValidationTask, result: ValidationResult) -> None:
        """发送告警通知"""
        try:
            # 检查是否需要告警
            if result.status == ValidationStatus.SUCCESS:
                return
            
            # 构建告警信息
            alert_content = {
                "task_id": task.id,
                "task_name": task.name,
                "validation_type": task.validation_type.value,
                "status": result.status.value,
                "error_message": result.error_message,
                "details": {
                    "total_records": result.total_records,
                    "matched_records": result.matched_records,
                    "mismatched_records": result.mismatched_records,
                    "missing_in_target": result.missing_in_target,
                    "missing_in_source": result.missing_in_source,
                    "schema_compatibility": result.schema_compatibility,
                    "data_type_mismatches": result.data_type_mismatches,
                    "record_count_mismatch": result.record_count_mismatch,
                    "data_mismatches": len(result.data_mismatches) if result.data_mismatches else 0
                }
            }
            
            # 这里可以根据需要发送告警，比如通过邮件、短信、企业微信等
            # 目前仅打印告警信息
            logger.warning(f"校验任务告警: {json.dumps(alert_content, indent=2)}")
            
            # 可以扩展实际的告警发送逻辑
            # if task.alert_config:
            #     await AlertService.send_alert(task.alert_config, alert_content)
        
        except Exception as e:
            logger.error(f"发送告警失败: {str(e)}")
