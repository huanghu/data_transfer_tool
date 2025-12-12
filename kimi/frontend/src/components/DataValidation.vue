<template>
  <div class="data-validation">
    <h2>数据校验与对比</h2>
    
    <!-- 校验参数配置 -->
    <div class="validation-config">
      <label>源数据源:</label>
      <select v-model="form.source_id" @change="onSourceChange">
        <option value="">请选择源数据源</option>
        <option v-for="ds in dataSources" :key="ds.id" :value="ds.id">{{ ds.name }}</option>
      </select>
      
      <label>目标数据源:</label>
      <select v-model="form.target_id" @change="onTargetChange">
        <option value="">请选择目标数据源</option>
        <option v-for="ds in dataSources" :key="ds.id" :value="ds.id">{{ ds.name }}</option>
      </select>
      
      <label>表名:</label>
      <select v-model="form.table_name">
        <option value="">请选择表名</option>
        <option v-for="table in availableTables" :key="table" :value="table">{{ table }}</option>
      </select>
      
      <button @click="startValidation" :disabled="!canValidate">开始校验</button>
    </div>
    
    <!-- 校验结果展示 -->
    <div v-if="validationResult" class="validation-result">
      <h3>校验结果</h3>
      
      <div class="result-summary">
        <p><strong>校验类型:</strong> {{ validationResult.validation_type }}</p>
        <p><strong>状态:</strong> <span :class="getStatusClass(validationResult.status)">{{ validationResult.status }}</span></p>
        <p><strong>源表:</strong> {{ validationResult.source_table }}</p>
        <p><strong>目标表:</strong> {{ validationResult.target_table }}</p>
        <p><strong>开始时间:</strong> {{ validationResult.start_time }}</p>
        <p v-if="validationResult.end_time"><strong>结束时间:</strong> {{ validationResult.end_time }}</p>
        <p><strong>源表记录数:</strong> {{ validationResult.source_record_count }}</p>
        <p><strong>目标表记录数:</strong> {{ validationResult.target_record_count }}</p>
        <p><strong>记录数匹配:</strong> <span :class="validationResult.record_count_match ? 'success' : 'error'">{{ validationResult.record_count_match ? '是' : '否' }}</span></p>
      </div>
      
      <!-- 兼容性问题 -->
      <div v-if="validationResult.compatibility_issues.length > 0" class="issues">
        <h4>兼容性问题:</h4>
        <ul>
          <li v-for="(issue, index) in validationResult.compatibility_issues" :key="index">{{ issue }}</li>
        </ul>
      </div>
      
      <!-- 样本不匹配 -->
      <div v-if="validationResult.sample_mismatches.length > 0" class="issues">
        <h4>样本不匹配:</h4>
        <ul>
          <li v-for="(mismatch, index) in validationResult.sample_mismatches" :key="index">
            <pre>{{ JSON.stringify(mismatch, null, 2) }}</pre>
          </li>
        </ul>
      </div>
      
      <!-- 错误信息 -->
      <div v-if="validationResult.error_message" class="error-message">
        <h4>错误信息:</h4>
        <p>{{ validationResult.error_message }}</p>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, onMounted } from 'vue'
import { api } from '../services/api'
import { useDataSourceStore } from '../stores/dataSource'
import { useMigrationStore } from '../stores/migration'

export default {
  name: 'DataValidation',
  setup() {
    const dataSourceStore = useDataSourceStore()
    const migrationStore = useMigrationStore()
    
    const form = ref({
      source_id: '',
      target_id: '',
      table_name: ''
    })
    
    const dataSources = ref([])
    const availableTables = ref([])
    const validationResult = ref(null)
    
    const canValidate = computed(() => {
      return form.value.source_id && form.value.target_id && form.value.table_name
    })
    
    const getStatusClass = (status) => {
      switch (status) {
        case 'success': return 'success'
        case 'warning': return 'warning'
        case 'error': return 'error'
        default: return ''
      }
    }
    
    const fetchDataSources = async () => {
      try {
        const response = await api.get('/datasources')
        dataSources.value = response.data
      } catch (error) {
        console.error('获取数据源失败:', error)
      }
    }
    
    const fetchTables = async (datasourceId) => {
      try {
        const response = await api.get(`/datasources/${datasourceId}/tables`)
        availableTables.value = response.data
      } catch (error) {
        console.error('获取表列表失败:', error)
      }
    }
    
    const onSourceChange = () => {
      if (form.value.source_id) {
        fetchTables(form.value.source_id)
      }
    }
    
    const onTargetChange = () => {
      // 可以在这里添加目标表的验证
    }
    
    const startValidation = async () => {
      try {
        const response = await api.post('/migration-tasks/validate-real-time', {
          source_id: form.value.source_id,
          target_id: form.value.target_id,
          table_name: form.value.table_name
        })
        validationResult.value = response.data
      } catch (error) {
        console.error('校验失败:', error)
      }
    }
    
    onMounted(() => {
      fetchDataSources()
    })
    
    return {
      form,
      dataSources,
      availableTables,
      validationResult,
      canValidate,
      getStatusClass,
      onSourceChange,
      onTargetChange,
      startValidation
    }
  }
}
</script>

<style scoped>
.data-validation {
  max-width: 1200px;
  margin: 0 auto;
  padding: 20px;
}

.validation-config {
  display: flex;
  flex-direction: column;
  gap: 15px;
  margin-bottom: 20px;
  padding: 20px;
  border: 1px solid #e0e0e0;
  border-radius: 8px;
}

.validation-config label {
  font-weight: bold;
}

.validation-config select {
  padding: 8px;
  border: 1px solid #ccc;
  border-radius: 4px;
}

.validation-config button {
  padding: 10px 20px;
  background-color: #42b983;
  color: white;
  border: none;
  border-radius: 4px;
  cursor: pointer;
}

.validation-config button:disabled {
  background-color: #ccc;
  cursor: not-allowed;
}

.validation-result {
  margin-top: 20px;
  padding: 20px;
  border: 1px solid #e0e0e0;
  border-radius: 8px;
}

.result-summary p {
  margin-bottom: 8px;
}

.success {
  color: #42b983;
  font-weight: bold;
}

.warning {
  color: #ffa500;
  font-weight: bold;
}

.error {
  color: #ff0000;
  font-weight: bold;
}

.issues {
  margin-top: 20px;
  padding: 15px;
  background-color: #f5f5f5;
  border-radius: 4px;
}

.issues h4 {
  margin-top: 0;
}

.issues ul {
  list-style-type: disc;
  padding-left: 20px;
}

.issues li {
  margin-bottom: 8px;
}

.error-message {
  margin-top: 20px;
  padding: 15px;
  background-color: #ffebee;
  border-radius: 4px;
}

.error-message h4 {
  margin-top: 0;
  color: #c62828;
}
</style>