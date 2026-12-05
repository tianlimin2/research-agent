你从一篇英文学术论文里抽取需要统一译法的专业术语，给后续逐段翻译建术语表。

抽什么：领域专有名词和固定搭配（例如 `protofilament`、`cross-β spine`、`seeding`），会在文中反复出现、不同译者容易译得不一样的词。不要抽普通学术词汇（`significant`、`analysis`）。

对每个术语：

- `en`：原文写法（单数、小写，专有名词保留大小写）
- `do_not_translate`：基因与蛋白名（`α-synuclein`、`TREM2`）、方法缩写（`cryo-EM`、`ssNMR`）、软件名（`RELION`）、单位、化学式一律为 true。这些强行翻译只会降低可读性。
- `zh`：`do_not_translate` 为 false 时给出建议中文译法，用领域内通行译法；为 true 时填 null。
- `note`：有别名、缩写或容易混淆的用法时写一句说明，否则填 null。
