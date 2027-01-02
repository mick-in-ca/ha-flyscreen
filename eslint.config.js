'use strict';

const js = require('@eslint/js');
const globals = require('globals');

module.exports = [
  { ignores: ['.venv/', 'dev/'] },
  js.configs.recommended,
  {
    files: [
      'custom_components/flyscreen/frontend/panel.js',
      'custom_components/flyscreen/frontend/icons.js',
      'tools/*.js',
      'examples/page_types/*.js',
      'custom_components/flyscreen/page_types/*.js',
    ],
    languageOptions: { ecmaVersion: 5, sourceType: 'script', globals: globals.browser },
  },
  {
    files: [
      'custom_components/flyscreen/frontend/preview-panel.js',
      'custom_components/flyscreen/frontend/sidebar-panel.js',
    ],
    languageOptions: { ecmaVersion: 2022, sourceType: 'module', globals: globals.browser },
  },
  {
    files: ['tests/page/*.js', 'tools/*.cjs', 'eslint.config.js'],
    languageOptions: { sourceType: 'commonjs', globals: globals.node },
  },
];
