import { createApp } from 'vue'
import App from './App.vue'
import './styles/base.css'
import './styles/motion.css'
import { installMotion } from './motion'

installMotion()

createApp(App).mount('#app')
