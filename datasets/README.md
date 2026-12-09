# Datasets

Camadas versionadas dos dados da empresa (`config/data_layers_policy.json`,
`docs/specifications/data_layers.md`):

- `raw/` (bruto): exatamente o que o conector somente leitura retornou, com colunas sensiveis mascaradas.
- `clean/` (limpo): limpeza estrutural e deterministica, cada acao justificada.
- `curated/` (pronto para uso): tratamento estatistico pelo `scripts/treat_dataset.py`.

Cada versao e `<camada>/<dataset>/<versao>/` com `data.csv` e `manifest.json`
(hash, linhagem e transformacoes); `current.json` aponta para a versao atual.
Arquivos grandes: mantenha o manifesto no git e use Git LFS para o `data.csv`.
