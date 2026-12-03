---
jupyter:
  jupytext:
    text_representation:
      extension: .md
      format_name: markdown
      format_version: '1.3'
      jupytext_version: 1.17.3
  kernelspec:
    display_name: Python 3
    language: python
    name: python3
---

# S3 Artifact Load
This is an example of how to use the `pydatalake` package to save and load artifacts from S3.

```python
%load_ext autoreload
%autoreload 2

import logging
logging.basicConfig(level=logging.INFO)
```

### Download to a specific path

```python
from pydatalake import download_artifact

s3_bucket = "my-bucket"
s3_object_key = "decision_science/models/uplift_discount_model/prd/ty24/v1_1_0.joblib"

model_path = download_artifact(
    s3_bucket=s3_bucket,
    s3_object_key=s3_object_key,
    local_path="uplift_discount_model.joblib",
)
```

```python
print(model_path.absolute())
```

### Download to a temporary file

If `local_path` is not specified, the artifact is downloaded to a temporary file.

```python
tmp_path = download_artifact(
    s3_bucket=s3_bucket,
    s3_object_key=s3_object_key,
)
```

```python
print(tmp_path.absolute())
```

#### Clean up the temporary file

```python
tmp_path.unlink(missing_ok=True)
```
