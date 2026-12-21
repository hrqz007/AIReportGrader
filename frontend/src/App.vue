<template>
  <el-container class="app-shell">
    <component
      :is="isMobile ? ElDrawer : ElAside"
      v-bind="sidebarProps"
      class="app-sidebar"
      :class="{ 'is-collapsed': collapsed && !isMobile }"
      @update:model-value="drawerOpen = $event"
    >
      <div class="brand">
        <img class="brand-mark" src="/favicon.png" alt="实验智评" width="36" height="36" />
        <div v-if="!collapsed || isMobile" class="brand-copy">
          <div class="brand-title">实验智评</div>
          <div class="brand-subtitle">课程实验报告智能评阅系统</div>
        </div>
        <el-tooltip v-if="isMobile" content="关闭导航" placement="bottom">
          <el-button class="navigation-toggle" text :icon="Close" aria-label="关闭导航" @click="drawerOpen = false" />
        </el-tooltip>
      </div>

      <el-menu router :default-active="$route.path" :collapse="collapsed && !isMobile" :collapse-transition="false" class="sidebar-menu" aria-label="主导航">
        <el-menu-item index="/">
          <el-icon><DataBoard /></el-icon>
          <span>工作台</span>
        </el-menu-item>

        <el-sub-menu index="base">
          <template #title>
            <el-icon><Collection /></el-icon>
            <span>基础数据</span>
          </template>
          <el-menu-item index="/courses">课程管理</el-menu-item>
          <el-menu-item index="/classes">教学班管理</el-menu-item>
          <el-menu-item index="/students">学生名单</el-menu-item>
          <el-menu-item index="/archives">学期归档</el-menu-item>
        </el-sub-menu>

        <el-sub-menu index="experiment">
          <template #title>
            <el-icon><Memo /></el-icon>
            <span>实验与评分</span>
          </template>
          <el-menu-item index="/experiments">实验任务</el-menu-item>
          <el-menu-item index="/rubrics">评分标准</el-menu-item>
        </el-sub-menu>

        <el-sub-menu index="workflow">
          <template #title>
            <el-icon><Operation /></el-icon>
            <span>批改流程</span>
          </template>
          <el-menu-item index="/grading-tasks">批改任务创建</el-menu-item>
          <el-menu-item index="/report-upload">报告上传</el-menu-item>
          <el-menu-item index="/report-parsing">解析与脱敏</el-menu-item>
          <el-menu-item index="/ai-scoring">AI 初评</el-menu-item>
          <el-menu-item index="/review">教师复核</el-menu-item>
          <el-menu-item index="/export-analysis">成绩导出与分析</el-menu-item>
        </el-sub-menu>

        <el-sub-menu index="settings">
          <template #title>
            <el-icon><Setting /></el-icon>
            <span>系统设置</span>
          </template>
          <el-menu-item index="/ai-config">AI 配置</el-menu-item>
          <el-menu-item index="/system-data">系统数据管理</el-menu-item>
          <el-menu-item index="/about">关于实验智评</el-menu-item>
        </el-sub-menu>
      </el-menu>

      <div class="sidebar-footer">
        <div class="runtime-dot"></div>
        <span v-if="!collapsed || isMobile">本地单机运行</span>
      </div>
    </component>

    <el-container class="content-shell">
      <el-header class="app-header">
        <el-tooltip :content="navigationLabel" placement="bottom">
          <el-button
            class="navigation-toggle"
            text
            :icon="isMobile ? Menu : (collapsed ? Expand : Fold)"
            :aria-label="navigationLabel"
            :aria-expanded="isMobile ? drawerOpen : !collapsed"
            @click="toggleNavigation"
          />
        </el-tooltip>
        <div class="header-title-block">
          <div class="header-title">{{ $route.meta.title || '实验智评' }}</div>
          <div v-if="$route.path !== '/'" class="header-subtitle">
            {{ $route.meta.description || '面向高校课程实验报告的智能评阅系统' }}
          </div>
        </div>
        <div class="header-actions">
          <el-tag effect="plain" type="success">V2 本地版</el-tag>
        </div>
      </el-header>

      <el-main class="app-main">
        <AutomaticBackupAlert />
        <router-view />
      </el-main>

      <el-alert
        v-if="globalApiError"
        class="global-api-error"
        type="error"
        show-icon
        closable
        :title="globalApiError"
        @close="globalApiError = ''"
      />
    </el-container>
  </el-container>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElAside, ElDrawer } from 'element-plus'
import { Close, Collection, DataBoard, Expand, Fold, Memo, Menu, Operation, Setting } from '@element-plus/icons-vue'
import AutomaticBackupAlert from '@/components/AutomaticBackupAlert.vue'

const route = useRoute()
const mobileQuery = window.matchMedia('(max-width: 800px)')
const isMobile = ref(mobileQuery.matches)
const collapsed = ref(false)
const drawerOpen = ref(false)
const navigationLabel = computed(() => isMobile.value ? '打开导航' : (collapsed.value ? '展开导航' : '收起导航'))
const sidebarProps = computed(() => isMobile.value
  ? { modelValue: drawerOpen.value, direction: 'ltr', size: 'min(288px, 88vw)', withHeader: false, title: '主导航' }
  : { width: collapsed.value ? '72px' : '248px' })

function toggleNavigation() {
  if (isMobile.value) drawerOpen.value = !drawerOpen.value
  else collapsed.value = !collapsed.value
}

function updateViewport(event) {
  isMobile.value = event.matches
  drawerOpen.value = false
}

watch(() => route.fullPath, () => { drawerOpen.value = false })

const globalApiError = ref('')
let globalApiErrorTimer = null

function handleApiError(event) {
  globalApiError.value = event.detail?.message || '请求失败'
  if (globalApiErrorTimer) window.clearTimeout(globalApiErrorTimer)
  globalApiErrorTimer = window.setTimeout(() => {
    globalApiError.value = ''
  }, 10000)
}

onMounted(() => {
  mobileQuery.addEventListener('change', updateViewport)
  window.addEventListener('app-api-error', handleApiError)
})

onUnmounted(() => {
  mobileQuery.removeEventListener('change', updateViewport)
  window.removeEventListener('app-api-error', handleApiError)
  if (globalApiErrorTimer) window.clearTimeout(globalApiErrorTimer)
})
</script>
