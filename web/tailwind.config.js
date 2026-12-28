/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      screens: { '3xl': '1920px' },
      colors: {
        accent: 'rgb(var(--accent-rgb) / <alpha-value>)',
        slate: { 950: '#101417', 900: '#192025', 800: '#293238', 700: '#3c4851',
          600: '#667682', 500: '#94a3ac', 400: '#acb9c1', 300: '#cad4da', 200: '#e0e6eb', 100: '#f4f7f8' },
      },
      textColor: { 'slate-600': '#91a2ad', 'slate-500': '#a1b0ba' },
      borderRadius: { '3xl': 'var(--card-radius)', '2xl': '1rem', xl: '.625rem', lg: '.5rem', md: '.375rem' },
      boxShadow: { '2xl': '0 10px 32px -12px rgb(0 0 0 / .4)' },
      fontFamily: {
        mono: ['JetBrains Mono', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
      },
    },
  },
  plugins: [],
};
