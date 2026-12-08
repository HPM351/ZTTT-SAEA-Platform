import * as echarts from "echarts";

// 全站图表共用的默认字号。图表库自带的默认是 12px，比正文的 13px 小一档，
// 作为 echarts.init 的第二个参数传入；各图表自己写明的字号不受影响。
export const CHART_THEME = "zttt";

echarts.registerTheme(CHART_THEME, {
  textStyle: { fontSize: 13 },
});
