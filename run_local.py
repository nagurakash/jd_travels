# Local preview only: fake AWS in memory, data is lost when you stop it
import os
from moto import mock_aws

os.environ.update(AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test", AWS_REGION="ap-south-1")
mock_aws().start()
import boto3

db = boto3.client("dynamodb", region_name="ap-south-1")
for name, keys in [("Users", ["email"]), ("Bookings", ["email", "booking_id"])]:
    db.create_table(TableName=name, BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in keys],
        KeySchema=[{"AttributeName": k, "KeyType": t} for k, t in zip(keys, ["HASH", "RANGE"])])
sns = boto3.client("sns", region_name="ap-south-1")
os.environ["SNS_TOPIC_ARN"] = sns.create_topic(Name="TravelGoAlerts")["TopicArn"]

from app import app
app.run(port=5000)
