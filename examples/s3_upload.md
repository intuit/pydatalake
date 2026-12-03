# S3 Artifact Upload

This is an example of how to use the `pydatalake` package to save and load artifacts from S3.

## Setup

First, set up autoreload and logging:

```python
%load_ext autoreload
%autoreload 2

import logging
logging.basicConfig(level=logging.INFO)
```

### Upload from a specific path

Import the upload function:

```python
from pydatalake import upload_artifact
```

Upload an artifact to S3:

```python
# Change this to your own bucket and object key

s3_bucket = "my-bucket"
s3_object_key = "models/test_artifact.joblib"
local_path = "../scratch/v1_1_0.joblib"

s3_url = upload_artifact(
    s3_bucket=s3_bucket,
    s3_object_key=s3_object_key,
    local_path=local_path,
)
```

This will output authentication and upload information:
```
INFO:pydatalake.auth:
Your AWS Temporary keys were successfully written in /Users/you/.aws/credentials file.

INFO:pydatalake._artifact:Uploaded artifact to s3://my-bucket/models/test_artifact.joblib
```

Check the returned S3 URL:

```python
print(s3_url)
```

Output:
```
s3://my-bucket/models/test_artifact.joblib
```

## Notes

- The function returns the S3 URL of the uploaded artifact
- AWS credentials are automatically managed through the authentication system
- Make sure the local file exists and the S3 bucket is accessible
- The function validates that the file extensions match between local and S3 paths
