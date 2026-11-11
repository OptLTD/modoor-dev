<template>
  <section class="panel modules-page">
    <header class="modules-head">
      <div class="modules-head-top">
        <div class="modules-title-row">
          <h1>{{ t('base.modules') }}</h1>
          <p class="muted">{{ t('base.modulesIntro') }}</p>
        </div>
        <input
          v-model="keyword"
          class="modules-search"
          type="search"
          :placeholder="t('base.modulesSearchPh')"
        />
      </div>
      <div v-if="allTags.length" class="tag-bar">
        <button
          type="button"
          class="tag-chip"
          :class="{ active: !activeTags.length }"
          @click="activeTags = []"
        >
          {{ t('common.all') }}
        </button>
        <button
          v-for="tag in allTags"
          :key="tag"
          type="button"
          class="tag-chip"
          :class="{ active: activeTags.includes(tag) }"
          @click="toggleTag(tag)"
        >
          {{ tag }}
        </button>
      </div>
    </header>

    <p v-if="error" class="error modules-error">{{ error }}</p>

    <div class="modules-scroll">
      <p v-if="!filtered.length && !error" class="muted empty-hint">{{ t('base.modulesEmpty') }}</p>

      <section
        v-for="group in groups"
        :key="group.id"
        class="origin-block"
      >
        <header class="origin-head">
          <h2>{{ group.title }}</h2>
          <span class="origin-count">{{ group.items.length }}</span>
        </header>
        <p v-if="!group.items.length" class="muted empty-hint">{{ group.empty }}</p>
        <div v-else class="module-grid">
          <article
            v-for="m in group.items"
            :key="m.id"
            class="module-card"
            :class="{ off: !m.enabled }"
          >
            <div class="card-top">
              <div class="card-title">
                <h2>{{ m.label || m.id }}</h2>
              </div>
              <div class="card-pills">
                <span class="state-pill" :class="m.enabled ? 'on' : 'off'">
                  {{ m.enabled ? 'enabled' : 'disabled' }}
                </span>
                <span v-if="m.kind === 'external'" class="state-pill" :class="m.online ? 'on' : 'off'">
                  {{ m.online ? 'online' : 'offline' }}
                </span>
              </div>
            </div>

            <p class="summary">{{ m.summary || '—' }}</p>

            <div v-if="displayTags(m).length" class="card-tags">
              <button
                v-for="tag in displayTags(m)"
                :key="tag"
                type="button"
                class="mini-tag"
                @click="toggleTag(tag)"
              >
                {{ tag }}
              </button>
            </div>

            <div class="card-foot">
              <div class="meta-row">
                <!-- <span v-if="m.kind === 'external'" class="meta">external</span> -->
                <span v-if="m.version" class="meta">v{{ m.version }}</span>
                <span class="layout-switch" role="group" :aria-label="t('base.menuLayout')">
                  <button
                    type="button"
                    class="layout-btn"
                    :class="{ on: menuOf(m.id) === 'top' }"
                    @click="onMenuLayout(m.id, 'top')"
                  >
                    {{ t('base.menuTop') }}
                  </button>
                  <button
                    type="button"
                    class="layout-btn"
                    :class="{ on: menuOf(m.id) === 'side' }"
                    @click="onMenuLayout(m.id, 'side')"
                  >
                    {{ t('base.menuSide') }}
                  </button>
                </span>
              </div>

              <button
                class="btn"
                type="button"
                @click="onToggle(m.id, !m.enabled)"
              >
                {{ m.enabled ? t('base.disable') : t('base.enable') }}
              </button>
            </div>
          </article>
        </div>
      </section>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n, type MenuLayout } from '@modoor/hooks'
import { listModules, setModuleMenu, toggleModule, type ModuleItem } from '../api/base'

const { t } = useI18n()

function menuOf(moduleId: string): MenuLayout {
  const hit = modules.value.find((item) => item.id === moduleId)
  return hit?.menuLayout === 'side' ? 'side' : 'top'
}

async function onMenuLayout(moduleId: string, layout: MenuLayout) {
  const prev = menuOf(moduleId)
  if (prev === layout) return
  modules.value = modules.value.map((item) =>
    item.id === moduleId ? { ...item, menuLayout: layout } : item,
  )
  try {
    await setModuleMenu(moduleId, layout)
  } catch (err) {
    modules.value = modules.value.map((item) =>
      item.id === moduleId ? { ...item, menuLayout: prev } : item,
    )
    error.value = err instanceof Error ? err.message : String(err)
  }
}
const error = ref('')
const keyword = ref('')
const modules = ref<ModuleItem[]>([])
const activeTags = ref<string[]>([])

/** Status / origin / risk noise — not useful as filter chips (page already groups by origin). */
const HIDDEN_TAGS = new Set([
  'enabled',
  'disabled',
  'online',
  'offline',
  'inbuilt',
  'module',
  // 'external',
  'lightapp',
  'app',
  'low',
  'medium',
  'high',
])

type OriginId = 'lightapp' | 'inbuilt' | 'module'

function moduleOrigin(m: ModuleItem): OriginId {
  if (m.origin === 'lightapp' || m.origin === 'inbuilt' || m.origin === 'module') {
    return m.origin
  }
  if (m.pkg === 'inbuilt') return 'inbuilt'
  if (m.pkg === 'lightapp') return 'lightapp'
  return 'module'
}

function displayTags(m: ModuleItem) {
  const mid = (m.id || '').toLowerCase()
  return (m.tags || []).filter((tag) => {
    const t = tag.toLowerCase()
    if (HIDDEN_TAGS.has(t)) return false
    // Module id as tag is redundant with the card title
    if (t === mid) return false
    return true
  })
}

const allTags = computed(() => {
  const set = new Set<string>()
  for (const m of modules.value) {
    for (const tag of displayTags(m)) set.add(tag)
  }
  return [...set].sort((a, b) => a.localeCompare(b, 'zh-CN'))
})

const filtered = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  const tags = activeTags.value
  return modules.value.filter((m) => {
    if (tags.length) {
      const mt = new Set(m.tags || [])
      if (!tags.every((t) => mt.has(t))) return false
    }
    if (!q) return true
    const hay = [
      m.id,
      m.label,
      m.summary,
      m.kind,
      m.version,
      moduleOrigin(m),
      ...(m.tags || []),
    ]
      .filter(Boolean)
      .join(' ')
      .toLowerCase()
    return hay.includes(q)
  })
})

const groups = computed(() => {
  const by = {
    lightapp: [] as ModuleItem[],
    inbuilt: [] as ModuleItem[],
    module: [] as ModuleItem[],
  }
  for (const m of filtered.value) {
    by[moduleOrigin(m)].push(m)
  }
  const groups = [
    {
      id: 'inbuilt',
      title: t('base.originBuiltin'),
      empty: t('base.originEmpty'),
      items: by.inbuilt,
    },
    {
      id: 'module',
      title: t('base.originAddon'),
      empty: t('base.originEmpty'),
      items: by.module,
    },
  ]
  if (by.lightapp.length) {
    groups.unshift({
      id: 'lightapp',
      title: t('base.originLightapp'),
      empty: t('base.originLightappHint'),
      items: by.lightapp,
    })
  }
  return groups
})

function toggleTag(tag: string) {
  if (activeTags.value.includes(tag)) {
    activeTags.value = activeTags.value.filter((t) => t !== tag)
  } else {
    activeTags.value = [...activeTags.value, tag]
  }
}

async function reload() {
  error.value = ''
  try {
    const res = await listModules()
    modules.value = res.modules || []
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  }
}

async function onToggle(id: string, enabled: boolean) {
  try {
    await toggleModule(id, enabled)
    await reload()
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  }
}

onMounted(reload)
</script>

<style scoped>
.modules-page {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 0;
  overflow: hidden;
}

.modules-head {
  position: sticky;
  top: 0;
  z-index: 2;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-bottom: 12px;
  margin: -4px 0 0;
  background: var(--panel);
  border-bottom: 1px solid var(--line);
}

.modules-head-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}

.modules-title-row {
  display: flex;
  align-items: baseline;
  gap: 12px;
  flex-wrap: wrap;
  min-width: 0;
  flex: 1;
}

.modules-error {
  flex-shrink: 0;
  margin: 10px 0 0;
}

.modules-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding-top: 14px;
}

.modules-head h1 {
  margin: 0;
  flex-shrink: 0;
}

.modules-head .muted {
  margin: 0;
  flex: 1;
  min-width: 12rem;
  font-size: 0.88rem;
  line-height: 1.4;
}

.modules-search {
  width: min(280px, 100%);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  padding: 8px 10px;
  font: inherit;
  background: #fff;
  flex-shrink: 0;
}

.tag-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.tag-chip {
  border: 1px solid var(--line);
  background: #fff;
  color: var(--muted);
  border-radius: var(--radius-pill);
  padding: 4px 10px;
  font: inherit;
  font-size: 0.82rem;
  cursor: pointer;
}

.tag-chip:hover {
  border-color: color-mix(in srgb, var(--accent) 40%, var(--line));
  color: var(--ink);
}

.tag-chip.active {
  background: #eef6f3;
  border-color: color-mix(in srgb, var(--accent) 45%, var(--line));
  color: var(--accent);
  font-weight: 600;
}

.origin-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.origin-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.origin-head h2 {
  margin: 0;
  font-size: 0.95rem;
  font-weight: 650;
}

.origin-count {
  font-size: 0.78rem;
  color: var(--muted);
}

.empty-hint {
  margin: 8px 0 0;
}

.module-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 14px;
}

.module-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  background: color-mix(in srgb, var(--panel) 92%, #eef1f4);
  box-shadow: 0 1px 0 color-mix(in srgb, var(--line) 50%, transparent);
}

.module-card.off {
  opacity: 0.72;
}

.card-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
}

.card-pills {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 6px;
}

.card-title h2 {
  margin: 0;
  font-size: 1.05rem;
  font-weight: 650;
}

.card-title .id {
  display: block;
  margin-top: 2px;
  font-size: 0.78rem;
}

.state-pill {
  flex-shrink: 0;
  font-size: 0.72rem;
  padding: 3px 8px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--line);
  text-transform: lowercase;
}

.state-pill.on {
  background: #eef6f3;
  color: var(--accent);
  border-color: color-mix(in srgb, var(--accent) 30%, var(--line));
}

.state-pill.off {
  background: #f5f1ea;
  color: var(--muted);
}

.summary {
  margin: 0;
  color: var(--muted);
  font-size: 0.9rem;
  line-height: 1.45;
  min-height: 2.6em;
}

.meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.meta {
  font-size: 0.75rem;
  color: var(--muted);
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  padding: 2px 6px;
  background: #fff;
}

.meta.lock {
  color: var(--accent);
}

.card-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.mini-tag {
  border: 0;
  background: #eef2ea;
  color: var(--ink);
  font: inherit;
  font-size: 0.75rem;
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  cursor: pointer;
}

.mini-tag:hover {
  background: #e2ebe4;
}

.card-foot {
  margin-top: auto;
  padding-top: 4px;
  display: flex;
  align-items: center;
  min-height: 32px;
  justify-content: space-between;
}
.card-foot .btn {
  margin-left: auto;
  font-size: 0.85rem;
  line-height: 1.25;
  padding: 4px 8px;
  border-radius: var(--radius-sm);
  background: #eef2ea;
  color: var(--ink);
  cursor: pointer;
}

.layout-switch {
  display: inline-flex;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: #fff;
}

.layout-btn {
  border: 0;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 0.75rem;
  padding: 3px 8px;
  cursor: pointer;
}

.layout-btn + .layout-btn {
  border-left: 1px solid var(--line);
}

.layout-btn.on {
  background: #eef6f3;
  color: var(--accent);
  font-weight: 600;
}
</style>
