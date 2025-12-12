#!/usr/bin/env python3
"""
测试数据校验与对比功能
"""

import asyncio
from datetime import datetime
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy import select

# 导入项目模块
from app.services.validation_service import ValidationService
from app.services.database_service import DatabaseConnection
from app.models.models import ValidationTask, ValidationType, ValidationStatus
from app.schemas.schemas import ValidationTaskCreate

# 导入项目数据库配置
from app.core.database import AsyncSessionLocal

async def test_validation():
    """测试数据校验功能"""
    async with AsyncSessionLocal() as session:
        # 1. 创建测试校验任务
        print("1. 创建测试校验任务...")
        task_data = ValidationTaskCreate(
            name="测试校验任务",
            description="这是一个测试校验任务",
            source_database_id=1,
            target_database_id=2,
            source_table="test_table",
            target_table="test_table_copy",
            validation_type=ValidationType.MIGRATION_POST,
            validation_mode="full",
            filter_condition="id < 1000"
        )
        
        db_task = ValidationTask(**task_data.dict())
        session.add(db_task)
        await session.commit()
        await session.refresh(db_task)
        
        print(f"创建的校验任务ID: {db_task.id}")
        
        # 2. 启动校验任务
        print("\n2. 启动校验任务...")
        try:
            await ValidationService.start_validation(session, db_task.id)
            print("校验任务已启动")
        except Exception as e:
            print(f"启动校验任务失败: {str(e)}")
            return
        
        # 3. 查询校验结果
        print("\n3. 查询校验结果...")
        result = await session.execute(select(ValidationTask).where(ValidationTask.id == db_task.id))
        task = result.scalar_one_or_none()
        
        if task:
            print(f"任务状态: {task.status}")
            print(f"开始时间: {task.start_time}")
            print(f"结束时间: {task.end_time}")
            print(f"持续时间: {task.duration:.2f}秒")
            print(f"总记录数: {task.total_records}")
            print(f"匹配记录数: {task.matched_records}")
            print(f"不匹配记录数: {task.mismatched_records}")
            print(f"目标表缺失记录数: {task.missing_in_target}")
            print(f"源表缺失记录数: {task.missing_in_source}")
            print(f"模式兼容性: {task.schema_compatibility}")
            print(f"记录数不匹配: {task.record_count_mismatch}")
            
            if task.data_type_mismatches:
                print("\n数据类型不匹配:")
                for mismatch in task.data_type_mismatches:
                    print(f"  - {mismatch}")
            
            if task.data_mismatches:
                print("\n数据不匹配:")
                for mismatch in task.data_mismatches[:5]:  # 只显示前5个不匹配
                    print(f"  - {mismatch}")
        
        # 4. 清理测试数据
        print("\n4. 清理测试数据...")
        await session.delete(db_task)
        await session.commit()
        
        print("测试完成!")

if __name__ == "__main__":
    asyncio.run(test_validation())
