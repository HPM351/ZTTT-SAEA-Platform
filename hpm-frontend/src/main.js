import { createApp } from 'vue'
import App from './App.vue'
import './styles/tokens.css'
import './assets/naive-theme-overrides.css'
import router from './router'
import naive from 'naive-ui'
import { installAuthInterceptor } from './utils/desktopBridge'

installAuthInterceptor()

const app = createApp(App)
app.use(router)
app.use(naive)
app.mount('#app')
