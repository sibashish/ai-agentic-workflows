# AWS RDS / Aurora Blue/Green Deployment

1\. What Is AWS RDS / Aurora Blue/Green Deployment?

An **Amazon RDS / Aurora Blue/Green Deployment** creates a fully managed, physically separate staging environment (**Green**) that mirrors your production cluster (**Blue**) and stays continuously synchronized with Blue via **PostgreSQL logical replication** until you trigger a switchover.

**Why We Need It & How Production Teams Use It**

* **Zero-Surprise Upgrades & Schema Changes:** Traditional in-place minor/major engine upgrades or heavy DDL changes (like creating large HNSW vector indexes or altering parameter groups) lock tables, cause replication lag, or introduce query plan regressions directly on production. With Blue/Green, you upgrade PostgreSQL (e.g., 16.15 → 16.x), test parameter changes, and validate application queries against live production data on **Green** before any user traffic touches it.  
* **Sub-Minute Switchover (\< 1 Minute Downtime) with Automatic Guardrails:** When you call switchover-blue-green-deployment, AWS blocks new writes on Blue, drains logical replication until Green is 100% caught up (0 lag), and swaps the cluster DNS endpoints (fde-pgvector-dev.cluster-...) so applications automatically route to Green without changing connection strings.  
* **Built-In Safety Net:** If replication lag is too high or Green has unhealthy nodes, AWS automatically aborts the switchover before impacting Blue—and after switchover, the old Blue cluster remains intact as a fallback snapshot/cluster until you explicitly delete it.

*(Important Production Prerequisite for PostgreSQL: Aurora PostgreSQL Blue/Green uses logical replication under the hood, which requires **rds.logical\_replication \= 1** on your cluster parameter group—a static parameter requiring a reboot—and every replicated table must have a primary key or REPLICA IDENTITY.)*

---

# High-level AWS CLI commands for performing a minor or major version upgrade on Aurora PostgreSQL using a Blue/Green deployment:

1. **Create a new cluster parameter group with rds.logical\_replication \= 1 (required prerequisite for PostgreSQL Blue/Green):**  
   bash

```
aws rds create-db-cluster-parameter-group --db-cluster-parameter-group-name my-bg-params --db-parameter-group-family aurora-postgresql16 --description "Enable logical replication" && aws rds modify-db-cluster-parameter-group --db-cluster-parameter-group-name my-bg-params --parameters "ParameterName=rds.logical_replication,ParameterValue=1,ApplyMethod=pending-reboot"
```

   

2. **Attach the parameter group to the Blue cluster and reboot all instances so logical replication takes effect:**

```
aws rds modify-db-cluster --db-cluster-identifier <cluster-id> --db-cluster-parameter-group-name my-bg-params --apply-immediately && aws rds reboot-db-instance --db-instance-identifier <instance-id>
```

   

3. **List valid minor (IsMajorVersionUpgrade==false) or major (IsMajorVersionUpgrade==true) upgrade target versions:**

```
aws rds describe-db-engine-versions --engine aurora-postgresql --engine-version <current-version> --query 'DBEngineVersions[0].ValidUpgradeTarget[*].{Version:EngineVersion,Major:IsMajorVersionUpgrade}' --output table
```

   

4. **Create the Blue/Green deployment pointing to the target engine version (and target parameter group if upgrading major versions):**

```
aws rds create-blue-green-deployment --blue-green-deployment-name <bg-name> --source <cluster-arn> --target-engine-version <target-version> --target-db-cluster-parameter-group-name <target-param-group>
```

   

5. **Poll the Blue/Green deployment status until it transitions from PROVISIONING to AVAILABLE:**

```
aws rds describe-blue-green-deployments --blue-green-deployment-name <bg-name> --query 'BlueGreenDeployments[0].{ID:BlueGreenDeploymentIdentifier,Status:Status,Target:Target}' --output table
```

   

6. **Execute the zero-downtime DNS switchover to promote the upgraded Green environment to production:**

```
aws rds switchover-blue-green-deployment --blue-green-deployment-identifier <bg-id> --switchover-timeout 300
```

   

7. **Monitor the switchover until status reaches SWITCHOVER\_COMPLETED:**

```
aws rds describe-blue-green-deployments --blue-green-deployment-identifier <bg-id> --query 'BlueGreenDeployments[0].Status' --output text
```

   

8. **Delete the Blue/Green deployment wrapper once validation is complete (leaves both clusters intact):**  
    

```
aws rds delete-blue-green-deployment --blue-green-deployment-identifier <bg-id>
```

   

9. **Delete the old Blue instances (\<cluster-id\>-old1) and old cluster to stop double billing:**  
    

```
aws rds delete-db-instance --db-instance-identifier <old-instance-id> --skip-final-snapshot && aws rds delete-db-cluster --db-cluster-identifier <cluster-id>-old1 --skip-final-snapshot
```

 

