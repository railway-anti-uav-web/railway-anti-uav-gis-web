// 三河站—大杨家坳段铁路低空走廊地理基准、在运铁路设施、作业田块与初始作业档案配置。
// 空间约束准则：
// 1. 地面露头铁路段（westExposedLine、exposedRailwayLine）独立生成 30 m / 100 m / 300–400 m / 500 m 预警带；
// 2. 大杨家坳地下短隧段（tunnelExemptLine）严格遵守地下隧道风险带豁免，不叠加红/橙地面风险带；
// 3. 界面标签仅保留真实铁路设施与标准低空监测业务要素，不含任何草稿占位符。
window.RAILWAY_GEO = {
  // 固定内置天地图在线影像与注记服务密钥
  tdtToken: "adbc83c1bbaed67b2181e686275eaa89",
  corridorCenter: [31.2728, 115.2028],
  corridorZoom: 14.75,

  // 默认实时风场：风速 6.8 m/s，吹向 206°（西南偏南，0° 正北顺时针）
  defaultWindSpeed: 6.8,
  defaultWindBearing: 206,

  // 西侧地面露头铁路正线（齐堂坳—大杨家坳短隧西口）
  westExposedLine: [
    [31.2667949, 115.1833677],
    [31.2681521, 115.1886463],
    [31.2694360, 115.1936674],
    [31.2703163, 115.1973152],
    [31.2708666, 115.1997185]
  ],

  // 东侧地面露头铁路正线（短隧东口—大杨家坳高墩桥—三河站）
  exposedRailwayLine: [
    [31.2712334, 115.2016068],
    [31.2717836, 115.2043104],
    [31.2724255, 115.2075720],
    [31.2730967, 115.2106190],
    [31.2736983, 115.2134943],
    [31.2742118, 115.2161121],
    [31.2747546, 115.2189445],
    [31.2752021, 115.2213478]
  ],

  // 大杨家坳山岭地下短隧段（列车在洞内连续推进里程，地面不设近轨红橙带）
  tunnelExemptLine: [
    [31.2708666, 115.1997185],
    [31.2712334, 115.2016068]
  ],

  // 离线参考卫星底图覆盖范围
  referenceBounds: [
    [31.2689816, 115.1977302],
    [31.2742199, 115.2096161]
  ],

  // 露头段落名称映射（索引与 [westExposedLine, exposedRailwayLine] 一一对应）
  exposedSectionNames: [
    "桥西露头段",
    "高墩桥—三河站露头段"
  ],

  // 既有铁路关键设施点位
  realFacilities: [
    {
      id: "FAC-SANHE",
      name: "三河站",
      roleText: "行车值守与走廊监测站",
      coord: [31.2736383, 115.2148713]
    },
    {
      id: "FAC-BRIDGE",
      name: "大杨家坳高墩桥",
      roleText: "咽喉高墩桥与光电监测点",
      coord: [31.2724255, 115.2075720]
    },
    {
      id: "FAC-TUNNEL-W",
      name: "大杨家坳短隧",
      roleText: "地下短隧豁免段",
      coord: [31.27105, 115.20066]
    }
  ],

  // 沿线地面探测站点（可在图层菜单按需开关）
  sensorStations: [
    {
      id: "SEN-RADAR-W",
      name: "桥西低空雷达站",
      type: "雷达 / 射频",
      rangeMeters: 1650,
      coord: [31.2685, 115.1934]
    },
    {
      id: "SEN-EO-BRIDGE",
      name: "高墩桥光电点",
      type: "光电跟踪",
      rangeMeters: 950,
      coord: [31.2720, 115.2062]
    },
    {
      id: "SEN-RADAR-E",
      name: "三河站监测点",
      type: "雷达 / UOM 接入",
      rangeMeters: 1950,
      coord: [31.2736383, 115.2148713]
    }
  ],

  // 重点作业田块与安全退避场地边界
  zones: {
    fieldA: {
      code: "3-42",
      name: "河铺村北长条田",
      areaMu: 41,
      coords: [
        [31.2813567, 115.2028513], [31.2814942, 115.2033556], [31.2814025, 115.2034521],
        [31.2811366, 115.2035272], [31.2808432, 115.2035594], [31.2804581, 115.2036560],
        [31.2802013, 115.2037632], [31.2798071, 115.2038598], [31.2794770, 115.2038598],
        [31.2790735, 115.2040529], [31.2787618, 115.2041388], [31.2783766, 115.2042675],
        [31.2780282, 115.2041924], [31.2776156, 115.2039993], [31.2775330, 115.2037096],
        [31.2775514, 115.2034843], [31.2779640, 115.2033448], [31.2784225, 115.2032912],
        [31.2786884, 115.2033877], [31.2790643, 115.2031946], [31.2795412, 115.2031302],
        [31.2799629, 115.2030659], [31.2804214, 115.2030015], [31.2807423, 115.2029157],
        [31.2810357, 115.2028620]
      ]
    },
    fieldB: {
      code: "2-43",
      name: "大杨家坳西侧田",
      areaMu: 49,
      coords: [
        [31.2712976, 115.1903951], [31.2714351, 115.1905131], [31.2715176, 115.1909852],
        [31.2714443, 115.1911354], [31.2711233, 115.1913393], [31.2707840, 115.1912534],
        [31.2704447, 115.1913071], [31.2701971, 115.1914573], [31.2699129, 115.1916397],
        [31.2696377, 115.1918006], [31.2693993, 115.1918221], [31.2691334, 115.1920474],
        [31.2690325, 115.1917148], [31.2689500, 115.1912856], [31.2688491, 115.1908779],
        [31.2690967, 115.1907063], [31.2694360, 115.1906848], [31.2698212, 115.1905560],
        [31.2701421, 115.1905024], [31.2705364, 115.1903844], [31.2709949, 115.1903629]
      ]
    },
    southSlope: {
      code: "林-01",
      name: "桥南山坡林地",
      areaMu: 36,
      coords: [
        [31.26955, 115.20980],
        [31.26965, 115.21195],
        [31.26845, 115.21190],
        [31.26835, 115.20975]
      ]
    },
    emergencyPadNW: {
      code: "H-01",
      name: "西侧安全退避空地",
      coords: [
        [31.27045, 115.19022],
        [31.27048, 115.19075],
        [31.26998, 115.19078],
        [31.26995, 115.19020]
      ]
    }
  },

  // 2-43 地块实景三维底板米制配准参数（与 PhysicsEngine.llToXY 严格对齐）
  field243Scene3D: {
    image: "./assets/scenes/base_panorama.jpg",
    closeupImage: "./assets/scenes/base_closeup.jpg",
    centerXY: { x: -1605, y: -22 },
    nativeW: 1920,
    nativeH: 978,
    ppm: 2.08
  },

  // 真实旋翼展开尺寸（米），用于局部预测窗按比例绘制机体
  mapWidths: {
    sprayer: 2.68,
    camera: 0.35,
    cargo: 3.08
  },

  // 初始报备作业计划与飞手档案列表（与实时监测目标双向关联）
  initialPlans: [
    {
      planId: "P-20261212-01",
      shortCode: "#P-01",
      fieldCode: "3-42",
      fieldName: "河铺村北长条田",
      pilotName: "老李",
      phone: "136****4109",
      uavModel: "T25 农业植保机",
      symbol: "sprayer",
      timeWindow: "08:00–10:30",
      windLimit: 7.0,
      status: "作业中",
      linkedTargetId: "A",
      note: "距轨约 820 m，常规水稻植保往返作业"
    },
    {
      planId: "P-20261212-02",
      shortCode: "#P-02",
      fieldCode: "2-43",
      fieldName: "大杨家坳西侧田",
      pilotName: "老张",
      phone: "138****5621",
      uavModel: "T1 重载植保机",
      symbol: "sprayer",
      timeWindow: "08:00–09:30",
      windLimit: 6.0,
      status: "作业中",
      linkedTargetId: "B",
      note: "南界临近桥西露头铁路约 115 m，山口南向阵风时易产生顺风漂移"
    },
    {
      planId: "P-20261212-03",
      shortCode: "#P-03",
      fieldCode: "林-01",
      fieldName: "桥南山坡林地",
      pilotName: "周师傅",
      phone: "135****7712",
      uavModel: "FC30 重载吊运机",
      symbol: "cargo",
      timeWindow: "08:10–11:00",
      windLimit: 8.0,
      status: "作业中",
      linkedTargetId: "D",
      note: "桥南山坡苗木吊运，距露头线 460 m 以上"
    },
    {
      planId: "P-20261212-04",
      shortCode: "#P-04",
      fieldCode: "2-31",
      fieldName: "杨家脑东临线田",
      pilotName: "李强",
      phone: "139****2048",
      uavModel: "T25 农业植保机",
      symbol: "sprayer",
      timeWindow: "08:40–10:10",
      windLimit: 6.0,
      status: "待飞 · 强风预警",
      linkedTargetId: null,
      note: "地块紧贴 100 m 近轨带，当前山口阵风超机型建议作业上限"
    },
    {
      planId: "P-20261212-05",
      shortCode: "#P-05",
      fieldCode: "3-23",
      fieldName: "夏家塆临线田",
      pilotName: "王建国",
      phone: "137****8835",
      uavModel: "T25 农业植保机",
      symbol: "sprayer",
      timeWindow: "16:00–17:30",
      windLimit: 6.0,
      status: "已改期",
      linkedTargetId: null,
      note: "07:15 收到阵风改期通知并确认调整至傍晚低风时段"
    }
  ],

  // 预设场景初始目标模板（实时世界启动或切换场景时加载，运行中可随时增删或投放新目标）
  aircraftTemplates: [
    {
      id: "A",
      symbol: "sprayer",
      modelName: "T25 农业植保机",
      title: "河铺北植保",
      pilotName: "老李",
      phone: "136****4109",
      planCode: "#P-01",
      fieldCode: "3-42",
      fieldName: "河铺村北长条田",
      registered: true,
      sourceText: "UOM 联网报备 + 雷达跟踪",
      battery: 78,
      payload: 12.0,
      baseSpeed: 10.0,
      ratedPayload: 30,
      desiredSpeed: 2.4,
      exitDesiredSpeed: 4.5,
      pilotDelaySec: 6,
      start: [31.28045, 115.20325],
      waypoints: [
        [31.27911, 115.20363],
        [31.27942, 115.20368],
        [31.28099, 115.20326],
        [31.28094, 115.20318]
      ],
      guideTarget: [31.28135, 115.20310],
      guideTargetName: "河铺北田头起降点"
    },
    {
      id: "B",
      symbol: "sprayer",
      modelName: "T1 重载植保机",
      title: "大杨家坳西植保",
      pilotName: "老张",
      phone: "138****5621",
      planCode: "#P-02",
      fieldCode: "2-43",
      fieldName: "大杨家坳西侧田",
      registered: true,
      sourceText: "UOM 联网报备 + 桥西雷达/光电",
      battery: 21,
      payload: 18.0,
      baseSpeed: 9.0,
      ratedPayload: 30,
      desiredSpeed: 3.0,
      exitDesiredSpeed: 4.6,
      pilotDelaySec: 6,
      maxDriftMeters: 235,
      // 位于 2-43 田南段作业折返点（距露头轨约 118 m），准备向东北田头飞回补给；
      // 平风时可正常往返，遇 6.8 m/s 南西风时发生抗风补偿饱和并向南侧铁轨漂移
      start: [31.269938, 115.191345],
      pastTrail: [
        [31.27022, 115.19098],
        [31.27012, 115.19114],
        [31.27002, 115.19126]
      ],
      waypoints: [
        [31.27085, 115.19205],
        [31.27118, 115.19105],
        [31.27035, 115.19068],
        [31.26995, 115.19132]
      ],
      guideTarget: [31.26996, 115.19045],
      guideTargetName: "西侧安全退避空地"
    },
    {
      id: "C",
      symbol: "camera",
      modelName: "小型多旋翼航拍机",
      title: "桥南未报备航拍",
      pilotName: "待核实飞手",
      phone: "未登记",
      planCode: "未匹配计划",
      fieldCode: "临桥空域",
      fieldName: "高墩桥南侧空域",
      registered: false,
      sourceText: "雷达 + 射频测向",
      battery: null, // 未联网目标无法读取遥测电量
      payload: null, // 未联网目标无法读取挂载重量
      assumedBattery: 75,
      assumedPayload: 0,
      baseSpeed: 12.0,
      ratedPayload: 1,
      desiredSpeed: 3.6,
      exitDesiredSpeed: 5.2,
      pilotDelaySec: 8,
      maxDriftMeters: 620,
      start: [31.27035, 115.20735],
      waypoints: [
        [31.26915, 115.20775],
        [31.26735, 115.20825],
        [31.26935, 115.20760]
      ],
      guideTarget: [31.26785, 115.20815],
      guideTargetName: "桥南 350 m 外村口空地"
    },
    {
      id: "D",
      symbol: "cargo",
      modelName: "FC30 重载吊运机",
      title: "桥南山坡吊运",
      pilotName: "周师傅",
      phone: "135****7712",
      planCode: "#P-03",
      fieldCode: "林-01",
      fieldName: "桥南山坡林地",
      registered: true,
      sourceText: "UOM 联网报备 + 东雷达跟踪",
      battery: 72,
      payload: 22.0,
      baseSpeed: 10.5,
      ratedPayload: 40,
      desiredSpeed: 2.3,
      exitDesiredSpeed: 4.2,
      pilotDelaySec: 6,
      start: [31.26915, 115.21055],
      waypoints: [
        [31.26885, 115.21160],
        [31.26855, 115.21040],
        [31.26915, 115.21055]
      ],
      guideTarget: [31.26840, 115.21125],
      guideTargetName: "桥南林地起降场"
    }
  ]
};
