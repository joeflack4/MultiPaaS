// The little that an app does around the help elements: routing, the theme, and the setting that hides the robot.
const elements = () => document.querySelectorAll('multipaas-help, multipaas-help-pages, multipaas-help-desk')
const theme = document.querySelector('#theme')
const assistant = document.querySelector('#assistant')
const kept = (key, fallback) => localStorage.getItem(`demo:${key}`) ?? fallback

function showRobot(on) {
  assistant.checked = on
  localStorage.setItem('demo:assistant', on ? 'on' : 'off')
  const robot = document.querySelector('multipaas-help')
  if (!on) robot?.remove()
  else if (!robot) {
    const added = document.createElement('multipaas-help')
    added.setAttribute('theme', theme.value)
    document.body.append(added)
  }
}

function setTheme(value) {
  theme.value = value
  localStorage.setItem('demo:theme', value)
  document.documentElement.dataset.theme = value
  for (const element of elements()) element.setAttribute('theme', value)
}

function route() {
  const [view = 'home', slug = '', anchor = ''] = location.hash.slice(1).split('/').map(decodeURIComponent)
  const pages = document.querySelector('multipaas-help-pages')
  pages.setAttribute('article', view === 'help' ? slug : '')
  pages.setAttribute('anchor', view === 'help' ? anchor : '')
  for (const section of document.querySelectorAll('main > section')) section.hidden = section.id !== (['help', 'desk'].includes(view) ? view : 'home')
}

theme.addEventListener('change', () => setTheme(theme.value))
assistant.addEventListener('change', () => showRobot(assistant.checked))
document.addEventListener('help-hide', () => showRobot(false))
addEventListener('hashchange', route)
showRobot(kept('assistant', 'on') === 'on')
setTheme(kept('theme', 'auto'))
route()
