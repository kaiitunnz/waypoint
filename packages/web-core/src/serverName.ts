// The rule a server holds its name to (`waypoint.server_identity`).
const SERVER_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$/;

export const SERVER_NAME_RULE = "Up to 32 letters, digits, -, _ or ., starting with a letter or digit.";

export const isServerName = (name: string): boolean => SERVER_NAME.test(name);
