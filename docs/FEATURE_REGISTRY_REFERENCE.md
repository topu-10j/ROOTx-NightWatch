# Person 3 Feature Registry Reference

The official Rule Language feature table (pages 11–15) defines 49 concrete features. All windows include both endpoints. All features use earlier accepted events unless marked current-inclusive.

| Feature | Events | Group key | Window | Operation | Current |
|---|---|---|---:|---|---|
| card_30m | CARD_TXN | card_id | 30m | count | No |
| card_cnt_5m | CARD_TXN | card_id | 5m | count | No |
| card_count_10m | CARD_TXN | card_id | 10m | count | No |
| card_max_120m | CARD_TXN | card_id | 120m | max amount | Yes |
| card_max_30m | CARD_TXN | card_id | 30m | max amount | No |
| card_txn_15m | CARD_TXN | card_id | 15m | count | No |
| agents_90m | MFS_CASHOUT | account_id | 90m | distinct agent_id | Yes |
| bills_20m | BILL_PAY | account_id | 20m | count | No |
| cash_count_60m | MFS_CASHOUT | customer.id | 60m | count | No |
| cash_max_45m | MFS_CASHOUT | account_id | 45m | max amount | No |
| cashouts_10m | MFS_CASHOUT | account_id | 10m | count | No |
| cp_senders_30m | TRANSFER | counterparty.account_id | 30m | distinct account_id | Yes |
| payers_60m | TRANSFER | counterparty.account_id | 60m | distinct account_id | No |
| senders_15m | TRANSFER | counterparty.account_id | 15m | distinct account_id | Yes |
| senders_to_cp_60m | TRANSFER | counterparty.account_id | 60m | distinct account_id | Yes |
| cust_amt_60m | TRANSFER, LOGIN | customer.id | 60m | sum amount | No |
| dev_big_60m | TRANSFER, MFS_CASHOUT | device_id | 60m | count amount >= 10000 | No |
| dev_fail_30m | LOGIN | device_id | 30m | count success=false | No |
| dev_people_60m | LOGIN, TRANSFER | device_id | 60m | distinct customer.id | No |
| devices_60m | LOGIN | customer.id | 60m | distinct device_id | No |
| failed_25m | LOGIN | customer.id | 25m | count success=false | No |
| failed_logins_20m | LOGIN | customer.id | 20m | count success=false | No |
| failed_logins_30m | LOGIN | customer.id | 30m | count success=false | No |
| failed_logins_45m | LOGIN | customer.id | 45m | count success=false | No |
| failed_logins_60m | LOGIN | customer.id | 60m | count success=false | No |
| last_memo | TRANSFER | account_id | All earlier | latest memo | No |
| last_out_memo | TRANSFER, MFS_CASHOUT | account_id | All earlier | latest memo | No |
| last_reset_method | PASSWORD_RESET | customer.id | All earlier | latest method | No |
| new_device | DEVICE_CHANGE | customer.id | All earlier | latest new_device_id | No |
| mins_since_device_change | DEVICE_CHANGE | customer.id | All earlier | floor minutes since latest | No |
| mins_since_fail | LOGIN | customer.id | All earlier | floor minutes since success=false | No |
| mins_since_login | LOGIN | customer.id | All earlier | floor minutes since success=true | No |
| mins_since_out | outgoing types | account_id | All earlier | floor minutes since latest | No |
| mins_since_reset | PASSWORD_RESET | customer.id | All earlier | floor minutes since latest | No |
| mins_since_sim_swap | SIM_SWAP | customer.id | All earlier | floor minutes since latest | No |
| out_cnt_60m | outgoing types | account_id | 60m | count | No |
| out_count_10m | outgoing types | account_id | 10m | count | No |
| out_count_15m | outgoing types | account_id | 15m | count | No |
| out_count_20m | outgoing types | account_id | 20m | count | No |
| out_count_25m | outgoing types | account_id | 25m | count | No |
| out_count_30m | outgoing types | account_id | 30m | count | No |
| out_new_sum_90m | TRANSFER | account_id | 90m | sum amount where counterparty.first_seen missing/null | No |
| out_sum_30m_inc | outgoing types | account_id | 30m | sum amount | Yes |
| out_sum_15m | outgoing types | account_id | 15m | sum amount | No |
| out_sum_30m | outgoing types | account_id | 30m | sum amount | No |
| out_sum_60m | outgoing types | account_id | 60m | sum amount | No |
| out_sum_90m | outgoing types | account_id | 90m | sum amount | No |
| small_card_10m | CARD_TXN | card_id | 10m | count amount <= 100 | No |
| tr_max_60m | TRANSFER | account_id | 60m | max amount | No |

Outgoing types are TRANSFER, MFS_CASHOUT, CARD_TXN and BILL_PAY. Empty count/sum/distinct results are 0; max/latest/minutes-since return null. Missing/null current group values make the feature missing.
