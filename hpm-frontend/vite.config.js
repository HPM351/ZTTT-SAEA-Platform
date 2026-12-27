import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url' // ✨ 新增 1：引入 node 原生的 URL 解析模块

// An isolated preview can point Vite at a second loopback API without
// changing the standard backend used by other development workspaces.
const devPort = Number(loadEnv('development', process.env.HPM_DATA_DIR || process.cwd(), 'HPM_DEV_').HPM_DEV_API_PORT || 8000)
const apiTarget = 'http://127.0.0.1:' + (Number.isInteger(devPort) && devPort > 0 && devPort <= 65535 ? devPort : 8000)
export default defineConfig({
  plugins: [vue()],
  
  // ✨ 新增 2：配置路径别名，让 Vite 认识 @
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url))
    }
  },
  
  server: {
    host: '0.0.0.0', // ✨ 新增：暴露局域网 IP
    port: 5173,
    proxy: {
      // 保持你原有的配置不变
      '/api': {
        target: apiTarget,
        changeOrigin: true,
        ws: true,
      },
      '/ws': {
        target: apiTarget,
        changeOrigin: true,
        ws: true,
      }
    }
  },

  build: {
    // 构建产物输出到后端目录下的 dist 文件夹，方便 main.py 直接读取
    outDir: '../dist', 
    emptyOutDir: true 
  }
})