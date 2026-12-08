module.exports = {
  nanoid: () => 'mock-id-' + Math.random().toString(36).substr(2, 9),
};
