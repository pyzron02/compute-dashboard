# API keys for the remaining collectors

All six are free. Each key goes into the repo as a GitHub Actions secret, never into code:
open https://github.com/pyzron02/compute-dashboard/settings/secrets/actions, click
**New repository secret**, and paste the name and value shown below.

Do them in any order; each collector switches on as soon as its secret exists.

## 1. AWS (on-demand and spot prices) — about 10 minutes

The pricing and spot-history APIs cost nothing, but they need an AWS account.

1. Sign in at https://console.aws.amazon.com (create a free account if needed).
2. Open **IAM → Users → Create user**. Name it `compute-dashboard`. Do not give it console access.
3. On the permissions step choose **Attach policies directly → Create policy → JSON** and paste:
   ```json
   {
     "Version": "2012-10-17",
     "Statement": [{
       "Effect": "Allow",
       "Action": ["pricing:GetProducts", "ec2:DescribeSpotPriceHistory"],
       "Resource": "*"
     }]
   }
   ```
   Name the policy `compute-dashboard-read-prices`, then attach it to the user. This key can read prices and nothing else.
4. Open the user → **Security credentials → Create access key → Application running outside AWS**.
5. Add two secrets: `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`.

## 2. Google Cloud (GPU and spot SKU prices) — about 5 minutes

1. Go to https://console.cloud.google.com and create a project named `compute-dashboard`.
2. Open **APIs & Services → Library**, search **Cloud Billing API**, click **Enable**.
3. Open **APIs & Services → Credentials → Create credentials → API key**.
4. Click **Edit API key → API restrictions → Restrict key** and tick only **Cloud Billing API**.
5. Add secret `GCP_API_KEY`.

Reading the public price catalog is free. If Google asks for a billing account, you can skip it for this API.

## 3. Vast.ai (marketplace GPU prices) — about 2 minutes

1. Sign up at https://cloud.vast.ai (no credit needed to read offers).
2. Open **Account → Keys** and copy the API key.
3. Add secret `VAST_API_KEY`.

Feeds the second-source rental prices in the dashboard's Trade signals (H100, H200, B200, B300 beside Nebius spot).

## 4. OpenRouter (daily tokens by model) — about 2 minutes

1. Sign up at https://openrouter.ai.
2. Open **Settings → Keys → Create key**. Set the credit limit to `0`, since the dashboard only reads usage data.
3. Add secret `OPENROUTER_API_KEY`.

Feeds daily token volumes for the top 50 models (OpenRouter's rankings dataset, CC BY 4.0).

## 5. RunPod (GPU rental prices) — about 2 minutes

1. Sign up at https://www.runpod.io (no credit needed to read prices).
2. Open **Settings → API Keys → Create API Key** and choose **Read only**.
3. Add secret `RUNPOD_API_KEY`.

Feeds RunPod secure, community and spot prices, the second marketplace source beside Vast.ai.

## 6. FRED (credit spreads) — about 2 minutes

FRED has refused its CSV download to GitHub Actions since Dec 19, 2026, so the credit spreads need its official API.

1. Sign in or create an account at https://fredaccount.stlouisfed.org (free).
2. Open **API Keys → Request API Key**, describe the use as "daily dashboard of public credit spreads", and copy the 32-character key.
3. Add secret `FRED_API_KEY`.

Feeds the high-yield, single-B and CCC spreads in the Trade signals and Perception sections.

## Check

When you're done, reply in the thread. I'll run the workflow and confirm each source collected data.
