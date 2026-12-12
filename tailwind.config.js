// Tailwind CSS build config (replaces the cdn.tailwindcss.com runtime compiler).
// Regenerate app/static/css/tailwind.min.css with: scripts/build-css.sh
// Colours come from the KDQ token block in app/static/css/styles.css (:root).
// Each token is an RGB channel triple so Tailwind opacity modifiers work.
const kdq = (name) => `rgb(var(--kdq-${name}-rgb) / <alpha-value>)`;

/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    './app/templates/**/*.html',
    './app/static/js/**/*.js',
  ],
  theme: {
    extend: {
      colors: {
        kdq: {
          forest: kdq('forest'),
          deep: kdq('deep'),
          ink: kdq('ink'),
          muted: kdq('muted'),
          paper: kdq('paper'),
          card: kdq('card'),
          sage: kdq('sage'),
          gold: kdq('gold'),
          'gold-hover': kdq('gold-hover'),
          rust: kdq('rust'),
          rule: kdq('rule'),
          field: kdq('field'),
          focus: kdq('focus'),
        },
        // Legacy LeagueLedger names used across templates, mapped onto the tokens
        'irish-green': kdq('forest'),
        'golden-ale': kdq('gold'),
        'cream-white': kdq('sage'),
        'black-stout': kdq('deep'),
        'guinness-red': kdq('rust'),
        // Neutral surfaces/text follow the KDQ palette instead of Tailwind's cool greys
        white: kdq('card'),
        gray: {
          50: kdq('paper'),
          100: kdq('sage'),
          200: kdq('rule'),
          300: kdq('field'),
          400: kdq('muted'),
          500: kdq('muted'),
          600: kdq('muted'),
          700: kdq('ink'),
          800: kdq('ink'),
          900: kdq('deep'),
        },
      },
      fontFamily: {
        // Font tokens from styles.css; a pub's look (app/tenant.py) swaps them per page.
        sans: ['var(--kdq-sans)'],
        serif: ['var(--kdq-serif)'],
        garamond: ['var(--kdq-serif)'],
      },
      ringColor: {
        DEFAULT: kdq('focus'),
      },
    },
  },
  plugins: [],
};
