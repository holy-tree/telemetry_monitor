/* Local wall-clock display for simulation records; wire timestamps stay in UTC. */
window.ESATimeDisplay = {
  localInput(value) {
    const date = new Date(value);
    return new Date(+date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 23);
  },
  localText(value) {
    return this.localInput(value).replace('T', ' ').replaceAll('-', '/');
  },
};
