/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        surface: {
          950: "#090b10",
          900: "#111520",
          800: "#1a2030",
          700: "#252e42",
        },
      },
    },
  },
  plugins: [],
};
