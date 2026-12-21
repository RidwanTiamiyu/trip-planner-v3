package edu.ncat.tml;

import com.conveyal.r5.analyst.cluster.RegionalTask;
import org.ipea.r5r.Process.FastDetailedItineraryPlanner;
import org.ipea.r5r.RoutingProperties;

import java.text.ParseException;
import java.util.concurrent.ForkJoinPool;

/**
 * r5r's detailed itineraries (its default "fast" planner) with a fix for driving routes.
 *
 * r5r (2.5) sets walk and bike speeds on each request but never ProfileRequest.carSpeed, so it stays at
 * R5's default of 2.22 m/s. R5's point-to-point street search (used for one route to one destination)
 * takes that speed as the top speed of its A* guess of the time left. Far too low a guess makes the
 * search greedy: drives come back as slow, near-straight routes on surface streets (Durham Station to
 * RTP: 40 min instead of about 22). R5's travel time matrix doesn't use this search and was always right.
 *
 * 36.11 m/s (130 km/h) is the value R5 itself falls back to when carSpeed is 0. It is above every road
 * speed in North Carolina, so the guess never overestimates and the search returns the fastest route.
 * The speed is used only for that guess (and the few meters from a point to the nearest street);
 * road speeds still come from the map.
 */
public class CarSpeedItineraryPlanner extends FastDetailedItineraryPlanner {
    public static final float HEURISTIC_CAR_SPEED_MS = 36.11f;

    public CarSpeedItineraryPlanner(ForkJoinPool pool, RoutingProperties props) {
        super(pool, props);
    }

    @Override
    protected RegionalTask buildRegionalTask(int index) throws ParseException {
        RegionalTask task = super.buildRegionalTask(index);
        task.carSpeed = HEURISTIC_CAR_SPEED_MS;
        return task;
    }
}
