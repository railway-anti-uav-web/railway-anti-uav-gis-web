// 读取原网页候选田和地表折线，调用原 JS 生成坐标、距离及航线供 Python 比对。
// 只导出测试需要的几何数据，不复制地图配置。
global.window = global;
const engine = require("../js/physics_engine");
require("../js/geo_data");
require("../js/candidate_fields_data");

const lines = [RAILWAY_GEO.westExposedLine, RAILWAY_GEO.exposedRailwayLine];
const sections = lines.map(line => line.map(engine.llToXY));
const fields = CANDIDATE_FIELDS.map(({code, coords}) => ({
  code, coords, route: engine.buildFieldWorkRoute(coords, sections)
}));

// 额外使用凹形田界、共线顶点、缺省折线，验证原函数的返回约定。
const extra = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const routes = extra.fields.map(coords => engine.buildFieldWorkRoute(coords));
const distances = extra.probes.map(({point, lines, flat}) =>
  engine.nearestOnTrackDetailed(point, lines, flat));
process.stdout.write(JSON.stringify({lines, sections, fields, routes, distances}));
