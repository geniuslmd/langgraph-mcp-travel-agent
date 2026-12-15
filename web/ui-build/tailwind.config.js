/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ["../../src/travel_agent/web/**/*.{py,html}"],
  theme: {
    extend: {
      colors: { paper: "#FAF6EF", ink: "#2B2622", persimmon: "#B4441C", sand: "#EFE8DB" },
      fontFamily: {
        sans: ['"Helvetica Neue"', "-apple-system", '"Hiragino Sans"', '"Noto Sans JP"', '"PingFang SC"', "sans-serif"],
      },
    },
  },
  plugins: [require("daisyui")],
  daisyui: { themes: ["light"] },
};
