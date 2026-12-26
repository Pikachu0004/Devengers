/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./okay-dev-vanilla/*.html",
    "./okay-dev-vanilla/*.js",
  ],
  theme: {
    extend: {
      colors: {
        acid: '#FCE205',
        gold: '#F7D070',
      },
      fontFamily: {
        sans: ['"Space Grotesk"', 'sans-serif'],
        display: ['"Space Grotesk"', 'sans-serif'],
        'serif-luxury': ['"Playfair Display"', 'serif'],
        cinzel: ['"Cinzel"', 'serif'],
        calligraphy: ['"Great Vibes"', 'cursive'],
      },
      boxShadow: {
        brutal: '4px 4px 0px 0px rgba(0,0,0,1)',
        'brutal-gold': '4px 4px 0px 0px #F7D070',
        'brutal-lime': '4px 4px 0px 0px #CDFF29',
        'glow-gold': '0 0 35px -5px rgba(247, 208, 112, 0.4)',
        soft: '0 15px 40px -10px rgba(0,0,0,0.4)',
      },
    },
  },
  plugins: [],
};
