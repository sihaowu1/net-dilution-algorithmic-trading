# Net Dilution Algorithmic Trading
## Why look into net dilution in tech companies?

```math
\text{Net Dilution}
=
\frac{\text{Stock-Based Compensation} - \text{Shares Repurchase}}
{\text{Market Cap}}
```

Many tech companies are issuing significant shares as part of employees' stock-based compensation (SBC) to attact and retain talent. On the other hand, the company wants to keep shares so that it can decide long-term trajectory. The company can only do this if it is in a good financial position. So, net dilution is a relevant signal for financial health. 

## Hypothesis

So, we hypothesize that a low net dilution means the price will increase, as a low net dilution signals strong financials. A high net dilution therefore means the price will decrease. 

## Backtesting Setup

We will only consider mid-cap tech companies. Large-cap have enough revenue to repurchase most shares, and small-cap heavily rely on SBC to invest revenue into the company's growth. 

```math
\text{Expected Net Dilution}
=
\frac{\text{TTM Stock-Based Compensation} - \text{TTM Shares Repurchase}}
{\text{Market Cap at signal date}}
```

The trading signal will be based on a trailing twelve month (TTM) of net dilution. So, we will only include firms into the cross-section strategy after one year, since they won't have a TTM until then. 

We choose to use a TTM because the market cap is calculated using the point-in-time diluted shares outstanding, which is in 10-K/10-Q fillings, released usually after the company's earnings date. By using the most recent 10-K/10-Q filling and the TTM, we can estimate the net dilution and hence long/short the stock on the earnings date when it is mispriced due to missing number of shares outstanding. 

```math
\text{Market Cap}
=
{\text{Price}} \times {\text{Diluted Shares Outstanding}}
```

Since every company is different, we will use z-score to normalize the net dilution. 
```math
\text{z} = \frac{\text{Expected Net Dilution} - \mu}{\sigma}
```

This strategy will long the tercile with the least net dilution and long the tercile with the most net dilution. 

To make the strategy aware of the market's drift, we test on individual stocks to determine what is a good threshold for long and short. We find that a short threshold of 0.25 as it is large enough to be considered slightly higher than average (i.e. a company repurchase very little or no any shares). On the other hand, we use a long threshold of 0.05 as this includes companies that retain stocks that are meaningly non-dilutive. So, the long and short tercile must meet those requirements. 

## Backtesting
The backtest will be done on:
* Lyft (LYFT)
* Uber (UBER)
* Snowflake (SNOW)
* Salesforce (CRM)
* Pinterest (PINS)
* Snapchat (SNAP)
* MangoDB (MDB)
* Roku (ROKU)
* Confluent (CFLT)

For each stock, the following data is used:
* Closing prices, from Yahoo Finance
* Point-in-time shares outstanding, from SEC EDGAR
* Cash flow SBC, from SEC EDGAR
* Shares repurchase, from SEC EDGAR

The following steps were applied to the data:
1. Compute TTM for shares repurchase and SBC
2. Compute market cap 
```math
\text{Market Cap}
=
{\text{Price}} \times {\text{Diluted Shares Outstanding}}
```
3. Compute expected net dilution
```math
\text{Expected Net Dilution}
=
\frac{\text{TTM Stock-Based Compensation} - \text{TTM Shares Repurchase}}
{\text{Market Cap}}
```
4. Z-score normalize the expected net dilution. 
5. Sort all tickers by their z-scored net dilution.
6. Backtest and plot results. 

## Results

![image](https://raw.githubusercontent.com/sihaowu1/net-dilution-algorithmic-trading/main/trading/charts/cross_section.png)

* Yellow Line: equal weight buy-and-hold for stocks in cross-section portfolio
* Blue Line: our strategy 
* Green Line: S&P500 
* Dotted Line: hold cash

## Analysis
We observe that our strategy trades successfully. This means that the signal is relevant. However, our thresholds may need to be adjusted for better performance. 

However, a short threshold is not adequately determined, as a high net dilution can also mean a company issues employee SBC to be able to invest cash for investments and growth. 

Additionally, we see that a deadzone between 0.05 and 0.25 is successful as the algorithm remained neutral when SNOW dropped from 2021 Q4 to 2022 Q1. Similarly, we see the same with Salesforce after its IPO, and Uber from 2022 Q1 to 2022 Q3. 

This strategy has a clear disadvantage: it updates every quarter. So, it cannot react between quarters. An improvement would be to track the drawdown of each stock and have a neutral position if it reached a maximum value between quarters. 

Another improvement to this strategy would be to adjust the thresholds for each stock individually, as Pinterest's and Confluent's positions were always long. 