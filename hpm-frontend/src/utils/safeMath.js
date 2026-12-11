/**
 * 公式排版：markdown 渲染器把 $…$ 和 $$…$$ 留成 .md-math 占位（里面是原始写法），这里换成 KaTeX 排好的。
 * KaTeX 连字体约 1.5 MB，只在正文里真有公式时才加载；没加载到或排不出来时，占位里的原始写法照旧显示。
 * 安全：关着 trust（\\href 这类不执行，只当文字），排不出来（报错或 KaTeX 自己标红）的一律保留原始写法。
 */
let katexLoading = null;

function loadKatex() {
  if (!katexLoading) {
    katexLoading = Promise.all([import("katex"), import("katex/dist/katex.min.css")])
      .then(([mod]) => mod.default)
      .catch((error) => {
        katexLoading = null;
        throw error;
      });
  }
  return katexLoading;
}

/** 把 root 里的公式占位换成排好的。返回有没有动手（页面上有公式且 KaTeX 加载到了）。 */
export async function mountMath(root) {
  const nodes = root ? Array.from(root.querySelectorAll(".md-math:not([data-done])")) : [];
  if (!nodes.length) return false;
  let katex;
  try {
    katex = await loadKatex();
  } catch (error) {
    return false;
  }
  for (const node of nodes) {
    // 等加载的这段时间里换了记录，旧的节点就不在页面上了
    if (!node.isConnected) continue;
    node.setAttribute("data-done", "1");
    let html = "";
    try {
      html = katex.renderToString(node.getAttribute("data-tex") || "", {
        displayMode: node.getAttribute("data-display") === "1",
        throwOnError: true,
        trust: false,
        strict: "ignore",
      });
    } catch (error) {
      html = "";
    }
    // #cc0000 是 KaTeX 给“命令不可信”的标红，等于没排出来
    if (!html || html.includes("#cc0000")) continue;
    const holder = document.createElement(node.getAttribute("data-display") === "1" ? "div" : "span");
    holder.className = node.getAttribute("data-display") === "1" ? "md-math-display" : "md-math-inline";
    holder.innerHTML = html;
    node.replaceWith(holder);
  }
  return true;
}
