require('dotenv').config({ path: '../.env' });
const axios = require('axios');
const redisConfig = require('../src/config/redis');
const { publishEvent } = require('../src/events/publisher');
const STREAMS = require('../src/events/streams');

const SUBREDDITS = [
  'programming', 'webdev', 'devops', 'rust', 'reactjs',
  'kubernetes', 'machinelearning', 'datascience', 'node',
  'python', 'javascript', 'golang', 'databases', 'flask',
  'django', 'angular', 'vue', 'svelte'
];

async function backfillReddit() {
  console.log('🔄 Starting Reddit backfill for v2...');
  
  // ensure redis is ready
  await redisConfig.getRedisClient();

  let totalCollected = 0;

  for (const sub of SUBREDDITS) {
    try {
      console.log(`📥 Fetching top posts from r/${sub}...`);
      // We use the public JSON API for simplicity in backfill
      const res = await axios.get(`https://www.reddit.com/r/${sub}/top.json?limit=100&t=month`, {
        headers: { 'User-Agent': 'InptPulse-v2-Backfill/1.0' }
      });

      const posts = res.data.data.children;

      for (const { data: post } of posts) {
        if (!post.selftext && !post.title) continue; // skip empty

        const payload = {
          source: 'reddit',
          external_id: post.id,
          title: post.title,
          content: post.selftext || '',
          author: post.author,
          timestamp: new Date(post.created_utc * 1000).toISOString(),
          metrics: { score: post.score, comments: post.num_comments }
        };

        await publishEvent(
          STREAMS.POST_COLLECTED,
          'PostCollected',
          `post:reddit:${post.id}`,
          'reddit-backfill',
          payload
        );
        totalCollected++;
      }
      
      // sleep to avoid rate limiting
      await new Promise(res => setTimeout(res, 2000));
    } catch (err) {
      console.error(`❌ Failed to fetch from r/${sub}:`, err.message);
    }
  }

  console.log(`🎉 Backfill complete! Published ${totalCollected} events to ${STREAMS.POST_COLLECTED}`);
  process.exit(0);
}

backfillReddit();
