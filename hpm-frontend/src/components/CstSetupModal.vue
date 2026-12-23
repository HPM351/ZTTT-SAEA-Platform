<template>
  <n-modal
    :show="visible && !blocked"
    :mask-closable="false"
    :close-on-esc="false"
    :auto-focus="false"
    transform-origin="center"
  >
    <div class="setup-modal-card" role="dialog" aria-modal="true" aria-labelledby="cst-setup-title">
      <div class="setup-header">
        <div class="setup-badge">
          <Cpu :size="16" :stroke-width="2" aria-hidden="true" />
          <span>首次启动环境配置</span>
        </div>
        <h2 id="cst-setup-title" class="setup-title">配置 CST 路径与实验数据库</h2>
        <p class="setup-desc">
          定位本机 <strong>CST Studio Suite</strong> 安装目录，并选择新建空数据库或直接指向已有数据库（<code>saea_data.db</code>）。
        </p>
      </div>

      <!-- ================= 第一块：CST 安装路径 ================= -->
      <div class="setup-block">
        <div class="section-row">
          <span class="section-label">1. CST Studio Suite 安装路径</span>
          <n-button size="tiny" quaternary :loading="scanning" @click="rescanCst">
            <template #icon><RefreshCw :size="13" /></template>
            重新扫描
          </n-button>
        </div>

        <div v-if="detectedList.length > 0" class="detected-list">
          <button
            v-for="item in detectedList"
            :key="item.python_path"
            type="button"
            class="detected-item"
            :class="{ 'is-selected': isSamePath(selectedPath, item.install_dir) || isSamePath(selectedPath, item.python_path) }"
            @click="pickDetected(item)"
          >
            <div class="detected-main">
              <span class="detected-version">{{ item.version }}</span>
              <span class="detected-source">{{ sourceLabel(item.source) }}</span>
            </div>
            <div class="detected-path" :title="item.install_dir">{{ item.install_dir }}</div>
          </button>
        </div>
        <div v-else class="detected-empty">
          暂未在常见目录或注册表自动发现 CST，请点击下方「浏览」手动选择安装根目录。
        </div>

        <div class="path-input-row">
          <n-input
            v-model:value="selectedPath"
            placeholder="例如：D:\CST Studio Suite 2024"
            clearable
            @keyup.enter="confirmAndEnter"
            @update:value="onPathEdited"
          />
          <n-button secondary :loading="browsing" @click="browseCstDir">
            <template #icon><FolderOpen :size="15" /></template>
            浏览
          </n-button>
          <n-button secondary :loading="verifying" :disabled="!selectedPath.trim()" @click="testPath">
            验证
          </n-button>
        </div>

        <div
          v-if="verifyFeedback"
          class="verify-banner"
          :class="verifyFeedback.valid ? 'is-ok' : 'is-err'"
          role="status"
        >
          <CheckCircle2 v-if="verifyFeedback.valid" :size="15" class="banner-icon" />
          <AlertCircle v-else :size="15" class="banner-icon" />
          <div class="banner-text">
            <strong>{{ verifyFeedback.valid ? "识别成功：" : verifyFeedback.requiresConfirm ? "签名提醒：" : "识别未通过：" }}</strong>
            <span>{{ verifyFeedback.detail }}</span>
            <div v-if="verifyFeedback.requiresConfirm && !verifyFeedback.valid" class="sibling-check">
              <n-checkbox :checked="allowUnverifiedCst" size="small" @update:checked="onTrustToggled">
                我确认这是本机真实的 CST 目录，跳过离线签名校验仍然使用
              </n-checkbox>
            </div>
          </div>
        </div>
      </div>

      <!-- ================= 第二块：数据库存放方式 ================= -->
      <div class="setup-block">
        <div class="section-row">
          <span class="section-label">2. 实验数据库（saea_data.db）</span>
        </div>

        <div class="mode-switch" role="radiogroup" aria-label="数据库初始化方式">
          <button
            type="button"
            class="mode-option"
            :class="{ 'is-selected': dbMode === 'new' }"
            @click="switchDbMode('new')"
          >
            <div class="mode-title">
              <Database :size="15" />
              <span>使用数据库目录</span>
            </div>
            <div class="mode-sub">首次使用时创建数据库，目录中已有同名库时沿用</div>
          </button>

          <button
            type="button"
            class="mode-option"
            :class="{ 'is-selected': dbMode === 'existing' }"
            @click="switchDbMode('existing')"
          >
            <div class="mode-title">
              <HardDrive :size="15" />
              <span>指向已有数据库</span>
            </div>
            <div class="mode-sub">直接沿用已有 saea_data.db，零拷贝保留历史记录</div>
          </button>
        </div>

        <!-- 新建模式 -->
        <div v-if="dbMode === 'new'" class="db-subpanel">
          <div class="path-input-row">
            <n-input
              v-model:value="newDbDir"
              placeholder="数据库存放目录（留空则使用默认数据目录）"
              clearable
            />
            <n-button secondary @click="browseNewDbDir">
              <template #icon><FolderOpen :size="15" /></template>
              选目录
            </n-button>
          </div>
          <div class="db-hint">将在该目录下自动初始化 <code>saea_data.db</code> 及所有数据表。</div>
        </div>

        <!-- 已有库模式 -->
        <div v-else class="db-subpanel">
          <div class="path-input-row">
            <n-input
              v-model:value="existingDbPath"
              placeholder="选择已有的 saea_data.db 文件路径"
              clearable
              @update:value="dbInspect = null"
              @blur="inspectExistingDb"
            />
            <n-button secondary @click="browseExistingDbFile">
              <template #icon><FolderOpen :size="15" /></template>
              选 .db 文件
            </n-button>
          </div>

          <div
            v-if="dbInspect"
            class="verify-banner"
            :class="dbInspect.is_valid_sqlite ? 'is-ok' : 'is-err'"
          >
            <CheckCircle2 v-if="dbInspect.is_valid_sqlite" :size="15" class="banner-icon" />
            <AlertCircle v-else :size="15" class="banner-icon" />
            <div class="banner-text">
              <div>{{ dbInspect.detail }}</div>
              <div
                v-if="dbInspect.is_valid_sqlite && (dbInspect.sibling_bo_runs || dbInspect.sibling_configs)"
                class="sibling-check"
              >
                <n-checkbox v-model:checked="linkSiblingWorkspace" size="small">
                  自动联动同级目录的
                  <span v-if="dbInspect.sibling_bo_runs">
                    BO 归档（{{ dbInspect.sibling_bo_runs_count }} 个任务）
                  </span>
                  <span v-if="dbInspect.sibling_bo_runs && dbInspect.sibling_configs">与</span>
                  <span v-if="dbInspect.sibling_configs">
                    页面配置（{{ dbInspect.sibling_configs_count }} 份）
                  </span>
                  ，避免历史 LLM 记录和灵敏度来源缺失
                </n-checkbox>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 操作区 -->
      <div class="setup-footer">
        <button type="button" class="skip-link" :disabled="submitting || (dbMode === 'existing' && !existingDbPath.trim())" @click="skipForNow">
          保存数据库选择，暂不配置 CST
        </button>
        <div class="footer-actions">
          <n-button
            type="primary"
            :loading="submitting"
            :disabled="!selectedPath.trim() || (dbMode === 'existing' && !existingDbPath.trim())"
            @click="confirmAndEnter"
          >
            识别并进入平台
          </n-button>
        </div>
      </div>
    </div>
  </n-modal>
</template>

<script setup>
import { ref, onMounted, watch } from "vue";
import axios from "axios";
import { useMessage } from "naive-ui";
import {
  AlertCircle,
  CheckCircle2,
  Cpu,
  Database,
  FolderOpen,
  HardDrive,
  RefreshCw,
} from "lucide-vue-next";
import { browseDirectory, browseFile } from "../utils/desktopBridge";

// completed：引导做完或跳过；visibility：窗口开着还是关着（App 用它错开别的引导窗口）
defineProps({ blocked: { type: Boolean, default: false } });
const emit = defineEmits(["completed", "visibility"]);
const message = useMessage();

const visible = ref(false);
watch(visible, (value) => emit("visibility", value));
const selectedPath = ref("");
const detectedList = ref([]);
const scanning = ref(false);
const browsing = ref(false);
const verifying = ref(false);
const submitting = ref(false);
const verifyFeedback = ref(null);
const allowUnverifiedCst = ref(false);
// 勾选时记下信任的是哪个目录，后端按目录核对；目录一改就得重新勾
const unverifiedTrustPath = ref("");

const onTrustToggled = (checked) => {
  allowUnverifiedCst.value = checked;
  unverifiedTrustPath.value = checked ? selectedPath.value.trim() : "";
};

const onPathEdited = () => {
  verifyFeedback.value = null;
  allowUnverifiedCst.value = false;
  unverifiedTrustPath.value = "";
};

// Database step state
const dbMode = ref("new"); // "new" | "existing"
const newDbDir = ref("");
const existingDbPath = ref("");
const dbInspect = ref(null);
const linkSiblingWorkspace = ref(true);
const initialDbSelection = ref(null);

const isSamePath = (a, b) =>
  Boolean(a && b && a.trim().toLowerCase() === b.trim().toLowerCase());

const sourceLabel = (src) => {
  const map = {
    settings: "已保存",
    registry: "注册表",
    env: "环境变量",
    scan: "磁盘扫描",
  };
  return map[src] || "已发现";
};

const pickDetected = (item) => {
  selectedPath.value = item.install_dir || item.python_path;
  onPathEdited();
};

const switchDbMode = (mode) => {
  dbMode.value = mode;
  if (mode === "existing" && existingDbPath.value.trim()) {
    inspectExistingDb();
  }
};

const loadStatus = async (forceOpen = false) => {
  try {
    const urlParams = new URLSearchParams(window.location.search);
    const forceWizard = forceOpen || urlParams.get("setup") === "1";
    const res = await axios.get("/api/setup/status", {
      params: forceWizard ? { force_wizard: true } : {},
    });
    const data = res.data;
    detectedList.value = data.detected_cst || [];
    if (data.cst_install_dir) {
      selectedPath.value = data.cst_install_dir;
    } else if (detectedList.value.length > 0 && !selectedPath.value) {
      selectedPath.value = detectedList.value[0].install_dir;
    }

    newDbDir.value = data.db_path && data.db_mode !== "existing"
      ? data.db_path.replace(/[\\/]saea_data\.db$/i, "")
      : data.default_data_dir || "";
    linkSiblingWorkspace.value = true;
    if (data.db_mode === "existing" && data.db_path) {
      dbMode.value = "existing";
      existingDbPath.value = data.db_path;
    } else {
      dbMode.value = "new";
    }

    initialDbSelection.value = data.setup_completed || data.cst_setup_skipped
      ? { mode: dbMode.value, path: dbMode.value === "existing" ? existingDbPath.value : newDbDir.value }
      : null;
    if (forceOpen || data.needs_cst_setup) {
      onPathEdited();
      dbInspect.value = null;
      visible.value = true;
      if (dbMode.value === "existing" && existingDbPath.value) {
        inspectExistingDb();
      }
    }
  } catch (err) {
    if (forceOpen) message.error(`无法打开环境配置：${err.response?.data?.detail || err.message}`);
  }
};

const rescanCst = async () => {
  scanning.value = true;
  try {
    const res = await axios.post("/api/setup/detect_cst");
    detectedList.value = res.data.detected_cst || [];
    if (detectedList.value.length > 0 && !selectedPath.value.trim()) {
      selectedPath.value = detectedList.value[0].install_dir;
    }
    message.info(
      detectedList.value.length > 0
        ? `扫描到 ${detectedList.value.length} 个 CST 安装路径`
        : "未扫描到新的 CST 安装目录",
    );
  } catch (err) {
    message.error(`扫描失败：${err.response?.data?.detail || err.message}`);
  } finally {
    scanning.value = false;
  }
};

const browseCstDir = async () => {
  browsing.value = true;
  try {
    const res = await browseDirectory({
      title: "选择 CST Studio Suite 安装目录",
      initialDir: selectedPath.value || "",
    });
    if (res.status === "success" && res.path) {
      selectedPath.value = res.path;
      onPathEdited();
      await testPath();
    } else if (res.status === "error") {
      message.warning(res.message || "无法打开目录选择框，请手动粘贴路径");
    }
  } catch (err) {
    message.warning(`无法打开目录选择框：${err.response?.data?.detail || err.message}`);
  } finally {
    browsing.value = false;
  }
};

const browseNewDbDir = async () => {
  try {
    const res = await browseDirectory({
      title: "选择新数据库存放目录",
      initialDir: newDbDir.value || "",
    });
    if (res.status === "success" && res.path) {
      newDbDir.value = res.path;
    } else if (res.status === "error") {
      message.warning(res.message || "无法打开目录选择框");
    }
  } catch (err) {
    message.warning(`浏览目录失败：${err.message}`);
  }
};

const browseExistingDbFile = async () => {
  try {
    const res = await browseFile({
      title: "选择已有的 saea_data.db 数据库文件",
      extensions: ["db"],
    });
    if (res.status === "success" && res.path) {
      existingDbPath.value = res.path;
      await inspectExistingDb();
    } else if (res.status === "error") {
      message.warning(res.message || "无法打开文件选择框");
    }
  } catch (err) {
    message.warning(`浏览文件失败：${err.message}`);
  }
};

const inspectExistingDb = async () => {
  const path = existingDbPath.value.trim();
  if (!path) {
    dbInspect.value = null;
    return;
  }
  try {
    const res = await axios.post("/api/setup/inspect_db", { path });
    if (existingDbPath.value.trim() !== path || dbMode.value !== "existing") return;
    dbInspect.value = res.data;
    if (res.data.db_path) {
      existingDbPath.value = res.data.db_path;
    }
  } catch (err) {
    if (existingDbPath.value.trim() !== path || dbMode.value !== "existing") return;
    dbInspect.value = {
      is_valid_sqlite: false,
      detail: err.response?.data?.message || err.message,
    };
  }
};

const testPath = async () => {
  const path = selectedPath.value.trim();
  if (!path) return;
  verifying.value = true;
  try {
    const res = await axios.post("/api/setup/verify_cst", {
      path,
      allow_unverified: allowUnverifiedCst.value,
      trust_path: unverifiedTrustPath.value,
    });
    if (selectedPath.value.trim() !== path) return;
    verifyFeedback.value = {
      valid: Boolean(res.data.valid),
      requiresConfirm: Boolean(res.data.requires_confirm),
      detail: res.data.detail || "",
    };
    if (res.data.valid && res.data.install_dir) {
      selectedPath.value = res.data.install_dir;
    }
  } catch (err) {
    if (selectedPath.value.trim() !== path) return;
    verifyFeedback.value = {
      valid: false,
      requiresConfirm: Boolean(err.response?.data?.requires_confirm),
      detail: err.response?.data?.message || err.response?.data?.detail || err.message,
    };
  } finally {
    verifying.value = false;
  }
};

const buildDbPayload = () => {
  const mode = dbMode.value;
  const path = mode === "existing" ? existingDbPath.value.trim() : newDbDir.value.trim();
  const initial = initialDbSelection.value;
  if (initial && initial.mode === mode && initial.path === path && linkSiblingWorkspace.value) {
    return { db_mode: "keep" };
  }
  return { db_mode: mode, db_path: path, link_sibling_workspace: Boolean(linkSiblingWorkspace.value) };
};

const completeSetup = async (options) => {
  const db = buildDbPayload();
  const res = await axios.post("/api/setup/complete_cst", { ...options, ...db });
  // restart_required 仅表示部分路径需要重启生效，数据库已经切换。
  if (db.db_mode !== "keep" && res.data.status === "success") {
    window.dispatchEvent(new CustomEvent("hpm-workspace-changed"));
  }
  return res;
};

const confirmAndEnter = async () => {
  if (submitting.value || !selectedPath.value.trim() || (dbMode.value === "existing" && !existingDbPath.value.trim())) return;
  submitting.value = true;
  try {
    const res = await completeSetup({
      path: selectedPath.value.trim(),
      skip: false,
      allow_unverified: allowUnverifiedCst.value,
      trust_path: unverifiedTrustPath.value,
    });
    verifyFeedback.value = {
      valid: true,
      requiresConfirm: false,
      detail: res.data.detail || "配置完成",
    };
    if (res.data.restart_required) message.warning("配置已保存，请重启应用以切换数据库。");
    else message.success(res.data.message || "环境配置完成");
    visible.value = false;
    emit("completed", res.data);
  } catch (err) {
    const data = err.response?.data;
    verifyFeedback.value = {
      valid: false,
      requiresConfirm: Boolean(data?.requires_confirm),
      detail: data?.message || data?.detail || err.message,
    };
  } finally {
    submitting.value = false;
  }
};

const skipForNow = async () => {
  if (submitting.value || (dbMode.value === "existing" && !existingDbPath.value.trim())) return;
  submitting.value = true;
  try {
    const res = await completeSetup({ skip: true });
    visible.value = false;
    if (res.data.restart_required) message.warning("已跳过 CST 配置，请重启应用以切换数据库。");
    else message.info(res.data.message || "已保存数据库选择，可随时在设置中配置 CST。");
    emit("completed", res.data);
  } catch (err) {
    message.error(err.response?.data?.message || err.message);
  } finally {
    submitting.value = false;
  }
};

defineExpose({ open: () => loadStatus(true) });

onMounted(() => {
  loadStatus(false);
});
</script>

<style scoped>
.setup-modal-card {
  width: min(640px, calc(100vw - 32px));
  max-height: calc(100vh - 48px);
  overflow-y: auto;
  padding: 26px 28px;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  background-image: var(--card-face-tint);
  box-shadow: var(--shadow-overlay);
  color: var(--text-primary);
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.setup-header {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.setup-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  width: fit-content;
  padding: 4px 10px;
  border-radius: var(--radius-pill);
  background-color: var(--accent-primary-soft);
  color: var(--accent-primary);
  font-size: var(--fs-caption);
  font-weight: 600;
}

.setup-title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.01em;
}

.setup-desc {
  margin: 0;
  font-size: var(--fs-body);
  line-height: 1.55;
  color: var(--text-secondary);
}

.setup-desc code,
.db-hint code {
  font-family: var(--font-mono);
  font-size: 12.5px;
  padding: 1px 5px;
  border-radius: 6px;
  background-color: var(--surface-subtle);
  color: var(--text-primary);
}

.setup-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border-radius: var(--radius-card);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.section-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.section-label {
  font-size: var(--fs-label);
  font-weight: 600;
  color: var(--text-primary);
}

.detected-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 132px;
  overflow-y: auto;
}

.detected-item {
  appearance: none;
  text-align: left;
  width: 100%;
  padding: 8px 12px;
  border-radius: var(--radius-control);
  border: 1px solid var(--border-default);
  background-color: var(--surface-card);
  color: var(--text-primary);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 2px;
  transition:
    border-color var(--dur-fast) var(--ease-out),
    background-color var(--dur-fast) var(--ease-out);
}

.detected-item.is-selected {
  border-color: var(--accent-primary-solid);
  background-color: var(--accent-primary-soft);
}

.detected-main {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.detected-version {
  font-size: var(--fs-body);
  font-weight: 600;
}

.detected-source {
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.detected-path {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.detected-empty {
  padding: 10px 12px;
  border-radius: var(--radius-control);
  background-color: var(--surface-card);
  color: var(--text-muted);
  font-size: var(--fs-caption);
}

.path-input-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.mode-switch {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.mode-option {
  appearance: none;
  text-align: left;
  padding: 10px 12px;
  border-radius: var(--radius-control);
  border: 1px solid var(--border-default);
  background-color: var(--surface-card);
  color: var(--text-primary);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 4px;
  transition:
    border-color var(--dur-fast) var(--ease-out),
    background-color var(--dur-fast) var(--ease-out);
}

.mode-option.is-selected {
  border-color: var(--accent-primary-solid);
  background-color: var(--accent-primary-soft);
}

.mode-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-body);
  font-weight: 600;
}

.mode-sub {
  font-size: 12.5px;
  color: var(--text-secondary);
  line-height: 1.4;
}

.db-subpanel {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.db-hint {
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.verify-banner {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--radius-control);
  font-size: var(--fs-caption);
  line-height: 1.5;
}

.verify-banner.is-ok {
  background-color: rgba(21, 115, 71, 0.11);
  color: #157347;
}

:global(.dark-mode) .verify-banner.is-ok {
  background-color: rgba(52, 211, 153, 0.12);
  color: #34d399;
}

.verify-banner.is-err {
  background-color: rgba(200, 30, 30, 0.1);
  color: #c81e1e;
}

:global(.dark-mode) .verify-banner.is-err {
  background-color: rgba(248, 113, 113, 0.12);
  color: #f87171;
}

.banner-icon {
  flex-shrink: 0;
  margin-top: 2px;
}

.banner-text {
  word-break: break-word;
  flex: 1;
}

.sibling-check {
  margin-top: 6px;
}

.setup-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-top: 8px;
  border-top: 1px solid var(--table-divider);
}

.skip-link {
  appearance: none;
  border: 0;
  background: transparent;
  padding: 4px 2px;
  font-family: inherit;
  font-size: var(--fs-caption);
  color: var(--text-muted);
  cursor: pointer;
}

.skip-link:hover {
  color: var(--text-secondary);
  text-decoration: underline;
}

.footer-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

@media (max-width: 600px) {
  .mode-switch {
    grid-template-columns: 1fr;
  }
}
</style>
