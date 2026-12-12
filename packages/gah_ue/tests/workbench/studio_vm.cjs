// 与浏览器一样按相对路径链接实际模块。同一上下文共享实例，不跨测试污染。
"use strict";
const vm = require("node:vm");
const path = require("node:path");
const fs = require("node:fs");

module.exports = async function loadStudio(entry, context, transform = (_, source) => source) {
  const root = path.dirname(entry);
  const cache = new Map();
  function read(filename) {
    if (!cache.has(filename)) {
      const source = transform(path.basename(filename), fs.readFileSync(filename, "utf8"));
      cache.set(filename, new vm.SourceTextModule(source, { identifier: filename, context }));
    }
    return cache.get(filename);
  }
  const main = read(entry);
  await main.link((specifier, parent) => {
    const filename = path.resolve(path.dirname(parent.identifier), specifier);
    if (!specifier.startsWith("./") || !filename.startsWith(root + path.sep)) {
      throw new Error("Unexpected Studio import: " + specifier);
    }
    return read(filename);
  });
  await main.evaluate();
  return main.namespace;
};
