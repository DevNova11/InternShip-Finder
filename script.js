const menuButton = document.querySelector('.menu-button');
const menuPanel = document.querySelector('.menu-panel');

menuButton.addEventListener('click', () => {
  const open = menuButton.getAttribute('aria-expanded') === 'true';
  menuButton.setAttribute('aria-expanded', String(!open));
  menuButton.setAttribute('aria-label', open ? 'Open menu' : 'Close menu');
  menuPanel.classList.toggle('open', !open);
  menuPanel.setAttribute('aria-hidden', String(open));
});

menuPanel.querySelectorAll('a').forEach((link) => link.addEventListener('click', () => {
  menuButton.setAttribute('aria-expanded', 'false');
  menuButton.setAttribute('aria-label', 'Open menu');
  menuPanel.classList.remove('open');
  menuPanel.setAttribute('aria-hidden', 'true');
}));

// A small, responsive point cloud gives the world its living, luminous center.
const canvas = document.querySelector('#stars');
const context = canvas.getContext('2d');
let particles = [];
let width = 0;
let height = 0;
let frame = 0;
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;

function resizeCanvas() {
  const rect = canvas.getBoundingClientRect();
  const scale = Math.min(devicePixelRatio || 1, 2);
  width = rect.width;
  height = rect.height;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  context.setTransform(scale, 0, 0, scale, 0, 0);
  particles = Array.from({ length: Math.round(width * .72) }, () => {
    const angle = Math.random() * Math.PI * 2;
    const radius = Math.sqrt(Math.random()) * width * .48;
    return { angle, radius, size: Math.random() * 1.9 + .25, alpha: Math.random() * .8 + .2, drift: (Math.random() - .5) * .0025 };
  });
}

function draw() {
  context.clearRect(0, 0, width, height);
  const centerX = width / 2;
  const centerY = height * .58;
  particles.forEach((particle) => {
    if (!reducedMotion) particle.angle += particle.drift;
    const x = centerX + Math.cos(particle.angle) * particle.radius;
    const y = centerY + Math.sin(particle.angle) * particle.radius;
    const fade = Math.max(0, 1 - particle.radius / (width * .51));
    context.beginPath();
    context.arc(x, y, particle.size, 0, Math.PI * 2);
    context.fillStyle = `rgba(244, 220, 255, ${particle.alpha * fade})`;
    context.shadowColor = '#d29cff';
    context.shadowBlur = particle.size > 1.2 ? 7 : 0;
    context.fill();
  });
  context.shadowBlur = 0;
  if (!reducedMotion) frame = requestAnimationFrame(draw);
}

new ResizeObserver(() => { cancelAnimationFrame(frame); resizeCanvas(); draw(); }).observe(canvas);
