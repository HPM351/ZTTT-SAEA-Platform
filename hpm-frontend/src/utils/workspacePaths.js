// Normalize only a new selection. A legacy root must survive a plain Save untouched.
export function storageRoot(value) {
  const raw = String(value ?? "").trim().replace(/^"(.*)"$/, "$1");
  if (!raw) return "";
  if (/^[\\/]{2}/.test(raw) || /^[a-z]:$/i.test(raw) || /\.db$/i.test(raw)) return raw;
  const windows = /^[a-z]:[\\/]/i.test(raw) || raw.includes("\\");
  const sep = windows ? "\\" : "/";
  const parts = raw.replace(/[\\/]+$/, "").replace(/[\\/]+/g, sep);
  if (!parts) return sep + "HPM_Data";
  if (/(^|[\\/])hpm_data$/i.test(parts)) return parts;
  return parts + sep + "HPM_Data";
}

function key(value) {
  const path = String(value || "").trim().replace(/[\\/]+$/, "").replace(/\\/g, "/");
  return /^[a-z]:/i.test(path) ? path.toLowerCase() : path;
}

export const samePath = (a, b) => key(a) === key(b);
export function childPath(parent, name) {
  if (!parent) return "";
  return parent.replace(/[\\/]+$/, "") + (parent.includes("\\") ? "\\" : "/") + name;
}

export function customLocations(form, base) {
  return [
    ["db_path", "数据库"],
    ["work_dir", "工程副本"],
    ["assistant_docs_dir", "AI 文档"],
    ["magic_runs_dir", "MAGIC 归档"],
  ].filter(([field]) => form[field]?.trim()
    && !(field === "db_path" && samePath(form[field], childPath(base, "saea_data.db"))))
    .map(([, label]) => label);
}

export function setupLocation(mode, database, folder, initial, link) {
  const path = database.trim();
  if (!folder.trim() && initial?.root) throw new Error("请选择 HPM_Data 的位置，或撤销选择。");
  const target = storageRoot(folder);
  const changedRoot = target && !samePath(initial?.root, folder) && !samePath(initial?.root, target);
  const sameDatabase = initial?.mode === mode && (mode === "new" || (samePath(path, initial.path) && link));
  if (changedRoot) {
    if (mode === "existing" && !sameDatabase) throw new Error("请先保存数据目录并重启，再单独关联已有数据库。");
    return { workspace_root: target, use_default_db: mode === "new" };
  }
  if (sameDatabase) return { db_mode: "keep" };
  return { db_mode: mode, db_path: mode === "existing" ? path : "", link_sibling_workspace: Boolean(link) };
}
