export const controlLabels = {
  pending: "已请求暂停",
  paused: "已暂停",
  resuming: "正在继续",
  stopping: "正在停止",
};

export function controlFromSnapshot(snapshot) {
  if (snapshot.task_status === "stopping") return "stopping";
  if (snapshot.pause_state) return snapshot.pause_state;
  // Older backends used paused for the request file alone.
  return snapshot.paused ? "pending" : "none";
}

export function setIslandControl(state, control) {
  if (controlLabels[control]) {
    state.controlState = control;
    state.phase = controlLabels[control];
  } else {
    delete state.controlState;
    delete state.phase;
  }
}
